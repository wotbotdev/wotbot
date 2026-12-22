import assert from "node:assert/strict";
import test from "node:test";

import axios from "axios";

import { listVirtualCatalogThingIds } from "./clients/wotbot.js";
import { config } from "./config.js";
import { handleEvent } from "./events.js";
import {
  __clearActiveThingsForTest,
  __setActiveThingForTest,
  activeCount,
  bindingsShapeEqual,
  errorDetail,
  reconcileDefinition,
  stopAll,
} from "./manager.js";
import { shutdownWot } from "./servient.js";
import { canaryEventBindings, skipWhileRunning } from "./triggers.js";
import type { VirtualThingBinding, VirtualThingDefinition } from "./types.js";

test("canaryEventBindings dry-runs emitted events without requiring real emission", async () => {
  const calls: unknown[][] = [];
  const definition: VirtualThingDefinition = {
    id: "virtual:things:counter",
    title: "Counter",
    description: "",
    td: {},
    version: 1,
    status: "active",
    bindings: [
      {
        affordance_type: "event",
        affordance_name: "tick",
        kind: "emitted",
        trigger: { kind: "interval", interval_seconds: 10 },
      },
      {
        affordance_type: "property",
        affordance_name: "ignored",
        kind: "computed",
      },
    ],
  };

  await canaryEventBindings(definition, async (...args: unknown[]) => {
    calls.push(args);
    return null;
  });

  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], "virtual:things:counter");
  assert.equal(calls[0][1], "tick");
  assert.deepEqual(calls[0][3], { dryRun: true });
});

test("canaryEventBindings uses explicit input for explicit events", async () => {
  const calls: unknown[][] = [];
  const definition: VirtualThingDefinition = {
    id: "virtual:things:manual",
    title: "Manual",
    description: "",
    td: {},
    version: 1,
    status: "active",
    bindings: [
      {
        affordance_type: "event",
        affordance_name: "signal",
        kind: "emitted",
        trigger: { kind: "explicit" },
      },
    ],
  };

  await canaryEventBindings(definition, async (...args: unknown[]) => {
    calls.push(args);
    return null;
  });

  assert.equal(calls.length, 1);
  assert.equal((calls[0][2] as Record<string, unknown>).trigger, "explicit");
  assert.deepEqual(calls[0][3], { dryRun: true });
});

test("errorDetail includes axios response body", () => {
  const error = Object.assign(new Error("Request failed"), {
    response: { data: { detail: "handler failed" } },
  });

  assert.match(errorDetail(error), /handler failed/);
});

test("bindingsShapeEqual ignores ordering but tracks affordances and triggers", () => {
  const a: VirtualThingBinding[] = [
    { affordance_type: "property", affordance_name: "temp", kind: "computed" },
    {
      affordance_type: "event",
      affordance_name: "tick",
      kind: "emitted",
      trigger: { kind: "interval", interval_seconds: 10 },
    },
  ];
  const reordered: VirtualThingBinding[] = [a[1], a[0]];
  assert.equal(bindingsShapeEqual(a, reordered), true);

  const triggerChanged: VirtualThingBinding[] = [
    a[0],
    {
      affordance_type: "event",
      affordance_name: "tick",
      kind: "emitted",
      trigger: { kind: "interval", interval_seconds: 30 },
    },
  ];
  assert.equal(bindingsShapeEqual(a, triggerChanged), false);

  const affordanceAdded: VirtualThingBinding[] = [
    ...a,
    { affordance_type: "action", affordance_name: "reset", kind: "computed" },
  ];
  assert.equal(bindingsShapeEqual(a, affordanceAdded), false);
});

// The same virtual Thing ID in two tenants, as WoTBot names it to this service.
const ALPHA = "urn:wotbot:thing:alpha:virtual:things:manual";
const BETA = "urn:wotbot:thing:beta:virtual:things:manual";

test("handleEvent emits events on the virtual Thing of the right tenant", async () => {
  const emitted: unknown[][] = [];
  for (const id of [ALPHA, BETA]) {
    __setActiveThingForTest(id, {
      emitEvent: (...args: unknown[]) => emitted.push([id, ...args]),
    });
  }
  const emit = (event: Record<string, unknown>) =>
    handleEvent({
      event_json: JSON.stringify({
        eventType: "virtualThingEventEmissionRequested",
        id: "virtual:things:manual",
        eventName: "signal",
        payload: { ok: true },
        ...event,
      }),
    });

  try {
    await emit({ tenantId: "beta", internalId: BETA });
    // Without the tenant it could be either of them.
    await emit({});
  } finally {
    __clearActiveThingsForTest();
  }

  assert.deepEqual(emitted, [[BETA, "signal", { ok: true }]]);
});

test("a deleted definition stops the virtual Thing of its tenant only", async (t) => {
  const deleted: string[] = [];
  t.mock.method(axios, "delete", async (url: string) => {
    deleted.push(decodeURIComponent(url.split("/").at(-1) || ""));
  });
  const destroyed: string[] = [];
  for (const id of [ALPHA, BETA]) {
    __setActiveThingForTest(id, { destroy: () => destroyed.push(id) });
  }
  const change = (event: Record<string, unknown>) =>
    handleEvent({
      event_json: JSON.stringify({
        eventType: "virtualThingDefinitionChanged",
        action: "delete",
        id: "virtual:things:manual",
        ...event,
      }),
    });

  try {
    await change({ internalId: ALPHA });
    await change({});
    assert.equal(activeCount(), 1);
  } finally {
    __clearActiveThingsForTest();
  }

  assert.deepEqual(destroyed, [ALPHA]);
  assert.deepEqual(deleted, [ALPHA]);
});

test("leftover catalog entries are found in every tenant", async (t) => {
  const items = [
    ALPHA,
    BETA,
    "urn:wotbot:thing:alpha:urn:dev:lamp",
    // A device that only looks like a virtual Thing further on.
    "urn:wotbot:thing:alpha:urn:dev:virtual:things:lamp",
  ].map((id) => ({ id }));
  t.mock.method(axios, "get", async () => ({
    data: { items, total: items.length },
  }));

  assert.deepEqual(await listVirtualCatalogThingIds(), [ALPHA, BETA]);
});

test("a source event names its Thing by the ID that the definition has", async () => {
  const source = "urn:wotbot:thing:alpha:urn:dev:lamp";
  const inputs: unknown[] = [];
  await canaryEventBindings(
    {
      id: ALPHA,
      title: "Manual",
      description: "",
      td: {},
      version: 1,
      status: "active",
      bindings: [
        {
          affordance_type: "event",
          affordance_name: "signal",
          kind: "emitted",
          trigger: {
            kind: "source_event",
            thing_id: source,
            event_name: "switched",
          },
        },
      ],
    },
    async (_thingId, _eventName, input) => {
      inputs.push((input as Record<string, unknown>).source_thing_id);
      return null;
    },
  );
  // WoTBot turns it back into the Thing's own ID before a handler sees it.
  assert.deepEqual(inputs, [source]);
});

test("a virtual Thing keeps its own address whatever starts first", async (t) => {
  // Both tenants chose the same title, from which node-wot makes addresses.
  Object.assign(config, {
    wotHost: "127.0.0.1",
    wotPort: 0,
    publicBaseUrl: "http://virtual-servient",
  });
  const definition = (id: string): VirtualThingDefinition => ({
    id,
    title: "Panel",
    description: "",
    td: { properties: { value: { type: "string", readOnly: true } } },
    version: 1,
    status: "active",
    bindings: [
      {
        affordance_type: "property",
        affordance_name: "value",
        kind: "computed",
      },
    ],
  });
  const catalog = new Map<string, any>();
  t.mock.method(axios, "put", async (_url: string, document: any) => {
    catalog.set(document.id, document);
    return { data: {} };
  });
  t.mock.method(axios, "delete", async () => ({ data: {} }));
  const addresses = async (...ids: string[]) => {
    for (const id of ids) {
      await reconcileDefinition(definition(id));
    }
    const found = Object.fromEntries(
      [ALPHA, BETA].map((id) => [
        id,
        catalog.get(id).properties.value.forms.map((form: any) => form.href),
      ]),
    );
    await stopAll();
    return found;
  };

  try {
    const before = await addresses(BETA, ALPHA);
    const after = await addresses(ALPHA, BETA);

    assert.deepEqual(after, before);
    assert.equal(catalog.get(ALPHA).title, "Panel");
    const shared = new Set(before[ALPHA]);
    assert.ok(before[ALPHA].length && before[BETA].length);
    assert.ok(!before[BETA].some((href: string) => shared.has(href)));
  } finally {
    await shutdownWot();
  }
});

test("an interval event is not evaluated again while it is still running", async () => {
  let finish = () => {};
  let calls = 0;
  const tick = skipWhileRunning(() => {
    calls += 1;
    return new Promise<void>((resolve) => {
      finish = resolve;
    });
  });
  tick();
  tick();
  assert.equal(calls, 1);
  finish();
  await new Promise((resolve) => setImmediate(resolve));
  tick();
  assert.equal(calls, 2);
});
