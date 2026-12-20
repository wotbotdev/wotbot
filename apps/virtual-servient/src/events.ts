import { config } from "./config.js";
import log from "./logger.js";
import { emitVirtualThingEvent, reconcileThingId } from "./manager.js";
import { getRedisClient } from "./redis.js";
import { errorDetail } from "./wot.js";

let stopped = false;

async function ensureGroup(): Promise<void> {
  const client = await getRedisClient();
  await client
    .xgroup(
      "CREATE",
      config.thingEventsStream,
      config.thingEventsGroup,
      "$",
      "MKSTREAM",
    )
    .catch((error: any) => {
      if (!String(error?.message || error).includes("BUSYGROUP")) {
        throw error;
      }
    });
}

function fieldsToObject(fields: string[]): Record<string, string> {
  const result: Record<string, string> = {};
  for (let index = 0; index < fields.length; index += 2) {
    result[fields[index] || ""] = fields[index + 1] || "";
  }
  return result;
}

/** Handles one published catalog or virtual event stream message. */
export async function handleEvent(
  fields: Record<string, string>,
): Promise<void> {
  const raw = fields.event_json;
  if (!raw) {
    return;
  }
  const event = JSON.parse(raw);
  // The Thing's own ID, in event.id, may exist in several tenants.
  const thingId = String(event.internalId || "");
  if (event.eventType === "virtualThingEventEmissionRequested") {
    const emitted = emitVirtualThingEvent(
      thingId,
      String(event.eventName || ""),
      event.payload,
    );
    if (!emitted) {
      log.warn(
        `Received emission request for inactive virtual Thing ${thingId || String(event.id || "")}`,
      );
    }
    return;
  }
  if (event.eventType !== "virtualThingDefinitionChanged") {
    return;
  }
  if (!thingId) {
    // From a WoTBot older than internal IDs; the next reconciliation covers it.
    log.warn(
      `Ignored a change of ${String(event.id || "")} without its tenant`,
    );
    return;
  }
  await reconcileThingId(thingId, String(event.action || "update"));
}

type StreamMessage = [id: string, fields: string[]];

/**
 * Handles stream messages one after the other. They belong to different tenants,
 * so one that fails must not lose the ones after it. It is acknowledged as well:
 * nothing reads it again, and the next reconciliation finds a missed change.
 */
export async function handleMessages(
  messages: StreamMessage[],
  acknowledge: (id: string) => Promise<unknown>,
): Promise<void> {
  for (const [id, fields] of messages) {
    await handleEvent(fieldsToObject(fields)).catch((error) =>
      log.warn(`Failed to handle event ${id}: ${errorDetail(error)}`),
    );
    await acknowledge(id);
  }
}

/** Starts the Redis stream loop that reconciles virtual Thing changes. */
export async function startDefinitionEventLoop(): Promise<void> {
  stopped = false;
  void (async () => {
    while (!stopped) {
      try {
        await ensureGroup();
        const client = await getRedisClient();
        const response = await client.xreadgroup(
          "GROUP",
          config.thingEventsGroup,
          config.thingEventsConsumer,
          "COUNT",
          10,
          "BLOCK",
          5000,
          "STREAMS",
          config.thingEventsStream,
          ">",
        );
        for (const [, messages] of (response || []) as [
          string,
          StreamMessage[],
        ][]) {
          await handleMessages(messages, (id) =>
            client.xack(config.thingEventsStream, config.thingEventsGroup, id),
          );
        }
      } catch (error) {
        if (!stopped) {
          log.warn(`Definition event loop failed: ${error}`);
          await new Promise((resolve) => setTimeout(resolve, 2000));
        }
      }
    }
  })();
}

/** Requests shutdown of the Redis stream loop. */
export function stopDefinitionEventLoop(): void {
  stopped = true;
}
