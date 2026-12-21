import {
  deleteCatalogThing,
  fetchDefinition,
  fetchDefinitions,
  invokeVirtualAction,
  listVirtualCatalogThingIds,
  readVirtualProperty,
  upsertCatalogThing,
} from "./clients/wotbot.js";
import log from "./logger.js";
import { getWot } from "./servient.js";
import {
  catalogTdWithMetadata,
  concreteCatalogTd,
  tdForProduce,
  thingPath,
} from "./td.js";
import { canaryEventBindings, startEventTriggers } from "./triggers.js";
import type {
  ThingDescription,
  VirtualThingBinding,
  VirtualThingDefinition,
} from "./types.js";
import {
  decodeInteractionValue,
  errorDetail,
  type EventSubscription,
  type ExposedThing,
  tolerateEndedSubscriptions,
} from "./wot.js";

type ActiveThing = {
  thing: ExposedThing;
  timers: NodeJS.Timeout[];
  subscriptions: EventSubscription[];
  version: number;
  definition: VirtualThingDefinition;
  catalogTd: ThingDescription;
};

const activeThings = new Map<string, ActiveThing>();
const pending = new Map<string, Promise<void>>();

export { errorDetail };

/** A stable key for a binding's exposed shape (ignores handler internals). */
function bindingShapeKey(binding: VirtualThingBinding): string {
  return JSON.stringify([
    binding.affordance_type,
    binding.affordance_name,
    binding.kind,
    binding.trigger ?? null,
  ]);
}

/**
 * Whether two binding sets expose the same affordances and triggers. When this
 * holds, a definition change is metadata-only (e.g. semantic enrichment) and the
 * produced Thing, its timers, and its subscriptions can be kept as-is.
 */
export function bindingsShapeEqual(
  a: VirtualThingBinding[],
  b: VirtualThingBinding[],
): boolean {
  if (a.length !== b.length) {
    return false;
  }
  const left = a.map(bindingShapeKey).sort();
  const right = b.map(bindingShapeKey).sort();
  return left.every((key, index) => key === right[index]);
}

async function disposeThing(active: ActiveThing): Promise<void> {
  for (const timer of active.timers) {
    clearInterval(timer);
  }
  await Promise.allSettled(
    active.subscriptions.map(async (subscription) => subscription?.stop?.()),
  );
  await Promise.resolve()
    .then(() => active.thing.destroy?.())
    .catch(() => undefined);
  await Promise.resolve()
    .then(() => active.thing.unexpose?.())
    .catch(() => undefined);
}

// Stopping a producer is temporary. Deleting its catalog TD also deletes shares.
async function stopActiveThing(thingId: string): Promise<void> {
  const active = activeThings.get(thingId);
  if (active) {
    activeThings.delete(thingId);
    await disposeThing(active);
  }
}

/** Reconciles one stored definition with the active produced Thing. */
export async function reconcileDefinition(
  definition: VirtualThingDefinition | null,
  thingId?: string,
): Promise<void> {
  const id = definition?.id ?? thingId;
  if (!id) {
    return;
  }
  // Periodic reconciliation and change events can overlap. A provisional
  // producer must finish or roll back before another starts for this ID.
  const previous = pending.get(id) ?? Promise.resolve();
  const next = previous
    .catch(() => undefined)
    .then(() => applyDefinition(id, definition));
  pending.set(id, next);
  try {
    await next;
  } finally {
    if (pending.get(id) === next) {
      pending.delete(id);
    }
  }
}

async function applyDefinition(
  id: string,
  definition: VirtualThingDefinition | null,
): Promise<void> {
  if (!definition) {
    await stopActiveThing(id);
    await deleteCatalogThing(id);
    return;
  }
  const current = activeThings.get(definition.id);
  if (definition.status !== "active") {
    await stopActiveThing(definition.id);
    return;
  }
  if (current?.version === definition.version) {
    return;
  }
  if (
    current &&
    bindingsShapeEqual(current.definition.bindings, definition.bindings)
  ) {
    await applyMetadataOnlyChange(current, definition);
    return;
  }
  await reproduceThing(definition);
}

/**
 * Applies a metadata-only definition change in place: the affordances and
 * triggers are unchanged, so the produced Thing, timers, and subscriptions stay
 * live and only the catalog TD is re-registered with the new metadata.
 */
async function applyMetadataOnlyChange(
  active: ActiveThing,
  definition: VirtualThingDefinition,
): Promise<void> {
  const catalogTd = catalogTdWithMetadata(
    active.catalogTd,
    { ...definition.td, id: definition.id, title: definition.title },
    definition.id,
  );
  await upsertCatalogThing(catalogTd);
  active.version = definition.version;
  active.definition = definition;
  active.catalogTd = catalogTd;
  log.info(
    `Updated virtual Thing ${definition.id} metadata to v${definition.version}`,
  );
}

/** Stops any current produced Thing and re-produces it from the definition. */
async function reproduceThing(
  definition: VirtualThingDefinition,
): Promise<void> {
  await stopActiveThing(definition.id);

  const wot = await getWot();
  const td = tdForProduce({
    ...definition.td,
    id: definition.id,
    title: definition.title,
  });
  const exposedThing = await wot.produce({
    ...td,
    title: thingPath(definition.id),
  });
  const active: ActiveThing = {
    thing: exposedThing,
    timers: [],
    subscriptions: [],
    version: definition.version,
    definition,
    catalogTd: {},
  };
  try {
    tolerateEndedSubscriptions(exposedThing);

    for (const binding of definition.bindings.filter(
      (binding) => binding.affordance_type === "property",
    )) {
      exposedThing.setPropertyReadHandler(binding.affordance_name, async () =>
        readVirtualProperty(definition.id, binding.affordance_name),
      );
    }
    for (const binding of definition.bindings.filter(
      (binding) => binding.affordance_type === "action",
    )) {
      exposedThing.setActionHandler(
        binding.affordance_name,
        async (input: unknown) =>
          invokeVirtualAction(
            definition.id,
            binding.affordance_name,
            await decodeInteractionValue(input),
          ),
      );
    }

    await canaryEventBindings(definition);
    await exposedThing.expose();
    active.catalogTd = await concreteCatalogTd(exposedThing, td, definition.id);
    await startEventTriggers(definition, active);
    await upsertCatalogThing(active.catalogTd);
  } catch (error) {
    await disposeThing(active);
    throw error;
  }
  activeThings.set(definition.id, active);
  log.info(`Produced virtual Thing ${definition.id} v${definition.version}`);
}

/**
 * Reconciles all stored definitions and stops stale active Things. They belong
 * to different tenants, so one that fails must not keep the others from it.
 */
export async function reconcileAll(): Promise<void> {
  const definitions = await fetchDefinitions();
  const activeIds = new Set(
    definitions
      .filter((definition) => definition.status === "active")
      .map((definition) => definition.id),
  );
  for (const existingId of [...activeThings.keys()]) {
    if (!activeIds.has(existingId)) {
      await stopActiveThing(existingId);
    }
  }
  await sweepOrphanCatalogThings(new Set(definitions.map((d) => d.id)));
  for (const definition of definitions) {
    await reconcileDefinition(definition).catch((error) =>
      log.warn(
        `Failed to start virtual Thing ${definition.id}: ${errorDetail(error)}`,
      ),
    );
  }
}

/**
 * Removes catalog TDs whose virtual Thing definition no longer exists. Each
 * candidate is re-checked against wotbot (404) before deletion so a malformed
 * or partial definitions response can never wipe live Things.
 */
async function sweepOrphanCatalogThings(
  definedIds: Set<string>,
): Promise<void> {
  let catalogIds: string[];
  try {
    catalogIds = await listVirtualCatalogThingIds();
  } catch (error) {
    log.warn(`Orphan catalog sweep skipped: ${errorDetail(error)}`);
    return;
  }
  for (const catalogId of catalogIds) {
    if (definedIds.has(catalogId)) {
      continue;
    }
    try {
      if ((await fetchDefinition(catalogId)) !== null) {
        continue;
      }
      await deleteCatalogThing(catalogId);
      log.info(`Removed orphan catalog TD ${catalogId}`);
    } catch (error) {
      log.warn(`Failed to remove orphan catalog TD ${catalogId}: ${error}`);
    }
  }
}

/** Reconciles one virtual Thing after a definition-change event. */
export async function reconcileThingId(
  thingId: string,
  action: string,
): Promise<void> {
  if (action === "delete") {
    await reconcileDefinition(null, thingId);
    return;
  }
  await reconcileDefinition(await fetchDefinition(thingId), thingId);
}

/** Emits an event on an active produced virtual Thing. */
export function emitVirtualThingEvent(
  thingId: string,
  eventName: string,
  payload: unknown,
): boolean {
  const active = activeThings.get(thingId);
  if (!active) {
    return false;
  }
  active.thing.emitEvent(eventName, payload);
  return true;
}

/** Stops every active produced virtual Thing. */
export async function stopAll(): Promise<void> {
  await Promise.allSettled(pending.values());
  await Promise.all(
    [...activeThings.keys()].map((thingId) => stopActiveThing(thingId)),
  );
}

/** Returns the number of active produced virtual Things. */
export function activeCount(): number {
  return activeThings.size;
}

/** Inserts an active Thing test double for unit tests. */
export function __setActiveThingForTest(
  thingId: string,
  thing: any,
  overrides: Partial<ActiveThing> = {},
): void {
  activeThings.set(thingId, {
    thing,
    timers: [],
    subscriptions: [],
    version: 0,
    definition: {
      id: thingId,
      title: "",
      description: "",
      td: {},
      version: 0,
      status: "active",
      bindings: [],
    },
    catalogTd: {},
    ...overrides,
  });
}

/** Clears active Thing test doubles after unit tests. */
export function __clearActiveThingsForTest(): void {
  activeThings.clear();
}
