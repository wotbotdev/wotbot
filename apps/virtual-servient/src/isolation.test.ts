import assert from "node:assert/strict";
import { once } from "node:events";
import http from "node:http";
import type { AddressInfo } from "node:net";
import test, { after, afterEach, before, beforeEach, mock } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";

import axios from "axios";

import { config } from "./config.js";
import { handleMessages } from "./events.js";
import {
  activeCount,
  reconcileAll,
  reconcileDefinition,
  stopAll,
} from "./manager.js";
import { getWot, shutdownWot } from "./servient.js";
import { thingPath } from "./td.js";
import type { VirtualThingBinding, VirtualThingDefinition } from "./types.js";

// This service runs the virtual Things of every tenant. Whatever happens to one
// of them must not reach the others.

const ALPHA = "urn:wotbot:thing:alpha:virtual:things:panel";
const ALPHA_SILENT = "urn:wotbot:thing:alpha:virtual:things:silent";
const BETA = "urn:wotbot:thing:beta:virtual:things:panel";
const SILENT_DEVICE = "urn:wotbot:thing:alpha:urn:dev:silent";

Object.assign(config, {
  wotHost: "127.0.0.1",
  wotPort: 0,
  publicBaseUrl: "",
  requestTimeoutMs: 300,
});

const definitions = new Map<string, VirtualThingDefinition>();
const devices = new Map<string, unknown>();
const catalog = new Map<string, any>();
let leftovers: string[] = [];

function define(
  id: string,
  trigger: VirtualThingBinding["trigger"] = { kind: "explicit" },
): VirtualThingDefinition {
  const definition: VirtualThingDefinition = {
    id,
    title: "Panel",
    description: "",
    td: {
      properties: {
        value: { type: "string", observable: true },
        fixed: { type: "string" },
      },
      events: { signal: { data: { type: "string" } } },
    },
    version: 1,
    status: "active",
    bindings: [
      {
        affordance_type: "event",
        affordance_name: "signal",
        kind: "emitted",
        trigger,
      },
    ],
  };
  definitions.set(id, definition);
  return definition;
}

function notFound(): Error {
  return Object.assign(new Error("Not found"), { response: { status: 404 } });
}

beforeEach(() => {
  definitions.clear();
  devices.clear();
  catalog.clear();
  leftovers = [];
  mock.method(axios, "get", async (url: string) => {
    const path = new URL(url).pathname;
    const id = decodeURIComponent(path.split("/").at(-1) || "");
    if (path === "/api/things") {
      const items = leftovers.map((leftover) => ({ id: leftover }));
      return { data: { items, total: items.length } };
    }
    if (path.endsWith("/servient/definitions")) {
      return { data: { definitions: [...definitions.values()] } };
    }
    if (leftovers.includes(id)) {
      throw new Error("WoTBot cannot answer");
    }
    const found = path.startsWith("/api/things/")
      ? devices.get(id)
      : definitions.get(id);
    if (!found) {
      throw notFound();
    }
    return { data: found };
  });
  mock.method(axios, "post", async () => ({ data: null }));
  mock.method(axios, "put", async (_url: string, document: any) => {
    catalog.set(document.id, document);
    return { data: {} };
  });
  mock.method(axios, "delete", async (url: string) => {
    catalog.delete(decodeURIComponent(url.split("/").at(-1) || ""));
    return { data: {} };
  });
});

afterEach(async () => {
  await stopAll();
  mock.restoreAll();
});

// An error that nothing catches ends the process, and with it everyone's Things.
const uncaught: unknown[] = [];
const remember = (error: unknown) => void uncaught.push(error);

before(async () => {
  await getWot();
  process.setUncaughtExceptionCaptureCallback(remember);
});

after(async () => {
  process.setUncaughtExceptionCaptureCallback(null);
  await shutdownWot();
});

/** Opens a long poll, as a subscriber does, and waits until it is registered. */
async function subscribe(
  thingId: string,
  path: "events/signal" | "properties/value/observable",
): Promise<http.ClientRequest> {
  const [section, name] = path.split("/") as [string, string];
  const url = catalog
    .get(thingId)
    [section][name].forms.map((form: any) => new URL(form.href))
    .find((candidate: URL) => candidate.pathname.endsWith(path));
  // node-wot advertises this computer's other addresses.
  url.hostname = "127.0.0.1";
  const request = http.get(url);
  request.on("error", () => undefined);
  await sleep(100);
  assert.equal(request.destroyed, false, "could not subscribe");
  return request;
}

/** Sends a GET request and returns the status of the answer, if there is one. */
async function status(
  thingId: string,
  path: string,
  headers: http.OutgoingHttpHeaders = {},
): Promise<number | undefined> {
  const [form] = catalog.get(thingId).events.signal.forms;
  const request = http.get({
    host: "127.0.0.1",
    port: new URL(form.href).port,
    path: path.replace("{thing}", thingPath(thingId)),
    headers,
    signal: AbortSignal.timeout(500),
  });
  try {
    const [response] = await once(request, "response");
    response.resume();
    return response.statusCode;
  } catch {
    return undefined;
  }
}

/** Makes node-wot give up a quiet subscription soon instead of in an hour. */
function shortenQuietHour(): void {
  const setTimeout = http.ServerResponse.prototype.setTimeout;
  mock.method(
    http.ServerResponse.prototype,
    "setTimeout",
    function (this: http.ServerResponse, _ms: number, callback: () => void) {
      return setTimeout.call(this, 200, callback);
    },
  );
}

test("a subscriber may disconnect after its virtual Thing was deleted", async () => {
  await reconcileDefinition(define(ALPHA));
  const subscriber = await subscribe(ALPHA, "events/signal");

  await reconcileDefinition(null, ALPHA);
  subscriber.destroy();
  await sleep(100);
  assert.deepEqual(uncaught.splice(0), []);
});

test("a subscriber may disconnect after an hour without an event", async () => {
  shortenQuietHour();
  await reconcileDefinition(define(ALPHA));
  const subscriber = await subscribe(ALPHA, "events/signal");

  await sleep(300);
  subscriber.destroy();
  await sleep(100);
  assert.deepEqual(uncaught.splice(0), []);
});

test("a deleted virtual Thing may have had an observed property", async () => {
  shortenQuietHour();
  await reconcileDefinition(define(ALPHA));
  const observer = await subscribe(ALPHA, "properties/value/observable");

  await reconcileDefinition(null, ALPHA);
  await sleep(300);
  observer.destroy();
  assert.deepEqual(uncaught.splice(0), []);
});

test("a request that node-wot fails on is refused", async () => {
  await reconcileDefinition(define(ALPHA));

  assert.deepEqual(
    [
      await status(ALPHA, "//"),
      await status(ALPHA, "/{thing}", { Host: "[" }),
      await status(ALPHA, "/{thing}/properties/fixed/observable"),
      await status(ALPHA, "/{thing}/events/signal?filter=%"),
    ],
    [400, 400, 400, 400],
  );
  assert.deepEqual(uncaught.splice(0), []);
  assert.equal(await status(ALPHA, "/{thing}"), 200);
});

/**
 * A device that takes a subscription to its event and does not answer. The
 * returned function answers after all and waits until the subscriber leaves.
 */
async function silentDevice(): Promise<() => Promise<void>> {
  const waiting: http.ServerResponse[] = [];
  const server = http.createServer((_request, response) => {
    waiting.push(response);
  });
  await new Promise<void>((resolve) =>
    server.listen(0, "127.0.0.1", () => resolve()),
  );
  const { port } = server.address() as AddressInfo;
  devices.set(SILENT_DEVICE, {
    "@context": "https://www.w3.org/2022/wot/td/v1.1",
    id: SILENT_DEVICE,
    title: "Silent",
    security: ["none"],
    securityDefinitions: { none: { scheme: "nosec" } },
    events: {
      pressed: {
        forms: [
          {
            href: `http://127.0.0.1:${port}/pressed`,
            op: "subscribeevent",
            subprotocol: "sse",
          },
        ],
      },
    },
  });
  return async () => {
    assert.equal(waiting.length, 1);
    const left = once(waiting[0], "close");
    waiting[0].writeHead(200, { "Content-Type": "text/event-stream" });
    waiting[0].flushHeaders();
    await left;
    server.close();
  };
}

test("shutdown and temporary disablement keep the catalog until deletion", async () => {
  const definition = define(ALPHA);
  await reconcileAll();
  await stopAll();
  assert.ok(catalog.has(ALPHA));
  await reconcileAll();
  await reconcileDefinition({ ...definition, status: "disabled" });
  assert.equal(activeCount(), 0);
  assert.ok(catalog.has(ALPHA));
  await reconcileDefinition(null, ALPHA);
  assert.ok(!catalog.has(ALPHA));
});

test("a timeout rolls back setup and the same version can start again", async () => {
  const answerLate = await silentDevice();
  const definition = define(ALPHA_SILENT, {
    kind: "source_event",
    thing_id: SILENT_DEVICE,
    event_name: "pressed",
  });
  try {
    await reconcileAll();
    assert.equal(activeCount(), 0);
    assert.ok(!catalog.has(ALPHA_SILENT));
  } finally {
    await answerLate();
  }
  const wot = await getWot();
  mock.method(wot, "consume", async () => ({
    subscribeEvent: async () => ({ stop: async () => undefined }),
  }));
  await Promise.all([
    reconcileDefinition(definition),
    reconcileDefinition(definition),
  ]);
  assert.equal(activeCount(), 1);
  assert.ok(catalog.has(ALPHA_SILENT));
});

test("a failed catalog update stops earlier subscriptions and preserves the old TD", async () => {
  const definition = define(ALPHA);
  await reconcileDefinition(definition);
  const old = catalog.get(ALPHA);
  const replacement = define(ALPHA, {
    kind: "source_event",
    thing_id: SILENT_DEVICE,
    event_name: "pressed",
  });
  replacement.version++;
  devices.set(SILENT_DEVICE, {});
  const wot = await getWot();
  const stop = mock.fn(async () => undefined);
  mock.method(wot, "consume", async () => ({
    subscribeEvent: async () => ({ stop }),
  }));
  mock.method(axios, "put", async () => {
    throw new Error("temporary outage");
  });
  await assert.rejects(reconcileDefinition(replacement), /temporary outage/);
  assert.equal(activeCount(), 0);
  assert.equal(stop.mock.callCount(), 1);
  assert.equal(catalog.get(ALPHA), old);
});

function defineThingsThatCannotStart(): void {
  define(ALPHA, {
    kind: "source_event",
    thing_id: "urn:wotbot:thing:alpha:urn:dev:gone",
    event_name: "pressed",
  });
  define(ALPHA_SILENT, {
    kind: "source_event",
    thing_id: SILENT_DEVICE,
    event_name: "pressed",
  });
}

test(
  "virtual Things start although others before them cannot",
  { timeout: 5000 },
  async () => {
    const answerLate = await silentDevice();
    defineThingsThatCannotStart();
    define(BETA);
    leftovers = ["urn:wotbot:thing:alpha:virtual:things:leftover"];

    try {
      await reconcileAll();
      assert.deepEqual([...catalog.keys()], [BETA]);
    } finally {
      await answerLate();
    }
  },
);

test(
  "changes of virtual Things apply although others before them fail",
  { timeout: 5000 },
  async () => {
    const answerLate = await silentDevice();
    defineThingsThatCannotStart();
    define(BETA);
    const acknowledged: string[] = [];
    const message = (id: string, json: string): [string, string[]] => [
      id,
      ["event_json", json],
    ];
    const change = (id: string, internalId: string) =>
      message(
        id,
        JSON.stringify({
          eventType: "virtualThingDefinitionChanged",
          internalId,
        }),
      );

    try {
      await handleMessages(
        [
          message("1", "not JSON"),
          change("2", ALPHA),
          change("3", ALPHA_SILENT),
          change("4", BETA),
        ],
        async (id) => void acknowledged.push(id),
      );
      assert.deepEqual([...catalog.keys()], [BETA]);
      assert.deepEqual(acknowledged, ["1", "2", "3", "4"]);
      assert.ok(activeCount() >= 1);
    } finally {
      await answerLate();
    }
  },
);
