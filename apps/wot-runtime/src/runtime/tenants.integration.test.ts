import assert from 'node:assert/strict';
import { createServer, type Server } from 'node:http';
import { after, before, mock, test } from 'node:test';

import axios from 'axios';
import { Redis } from 'ioredis';

import { config } from '../config/env.js';
import { decodePayloadEnvelope, encodePayloadEnvelope } from '../services/payloads.js';
import { closeValkeyClient } from '../services/valkey-client.js';
import { handleInvokeAction, handleReadProperty } from './operations.js';
import { getServient, shutdownWot } from './servient.js';

// Two tenants registered the same device ID, each with a server and a token of
// its own. WoTBot names their Things by internal IDs, which have the tenant.
// This runtime keeps credentials and cached answers by the ID it is given, and
// must never mix them up: one tenant's token would go to the other's server.
const TENANTS = ['alpha', 'beta'];
const internalId = (tenant: string) => `urn:wotbot:thing:${tenant}:urn:maker:device:1`;

const originalConfig = { ...config };
const cache = new Map<string, string>();
const received: Array<{ server: string; url?: string; authorization?: string }> = [];
const documents = new Map<string, Record<string, unknown>>();
const servers: Server[] = [];

async function startDevice(name: string): Promise<string> {
  const server = createServer((request, response) => {
    received.push({ server: name, url: request.url, authorization: request.headers.authorization });
    response.setHeader('Content-Type', 'application/json');
    response.end(JSON.stringify({ from: name }));
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  servers.push(server);
  const address = server.address();
  assert.ok(address && typeof address === 'object');
  return `http://127.0.0.1:${address.port}`;
}

function device(id: string, base: string): Record<string, unknown> {
  const form = (path: string, op: string) => ({
    href: `${base}/${path}`,
    op: [op],
    'htv:methodName': 'GET',
    contentType: 'application/json',
  });
  return {
    '@context': 'https://www.w3.org/2022/wot/td/v1.1',
    id,
    title: 'Device',
    security: ['bearer_sc'],
    securityDefinitions: { bearer_sc: { scheme: 'bearer' } },
    properties: { status: { type: 'object', readOnly: true, forms: [form('status', 'readproperty')] } },
    // Safe, so its answers are cached.
    actions: { report: { safe: true, output: { type: 'object' }, forms: [form('report', 'invokeaction')] } },
  };
}

before(async () => {
  for (const tenant of TENANTS) {
    documents.set(internalId(tenant), device(internalId(tenant), await startDevice(tenant)));
  }
  Object.assign(config, { cacheEnabled: true, secretsRefreshIntervalMs: 0 });
  mock.method(axios, 'get', async (url: string) => ({
    data: structuredClone(documents.get(decodeURIComponent(url.split('/').at(-1) || ''))),
  }));
  mock.method(globalThis, 'fetch', async () =>
    Response.json(
      Object.fromEntries(
        TENANTS.map((tenant) => [
          internalId(tenant),
          { entries: [{ security_name: 'bearer_sc', scheme: 'bearer', credentials: { token: `${tenant}-token` } }] },
        ]),
      ),
    ),
  );
  mock.method(Redis.prototype, 'connect', async () => undefined);
  mock.method(Redis.prototype, 'get', async (key: string) => cache.get(key) ?? null);
  mock.method(Redis.prototype, 'set', async (key: string, value: string) => {
    cache.set(key, value);
    return 'OK';
  });
  mock.method(Redis.prototype, 'quit', async () => 'OK');
});

after(async () => {
  await shutdownWot();
  await getServient()?.shutdown();
  await closeValkeyClient();
  await Promise.all(servers.map((server) => new Promise((resolve) => server.close(resolve))));
  Object.assign(config, originalConfig);
  mock.restoreAll();
});

const target = (tenant: string, affordanceName: string) => ({
  target: { thingId: internalId(tenant), affordanceName },
});

test('each tenant reaches its own device with its own credentials', async () => {
  for (const tenant of TENANTS) {
    const result = await handleReadProperty(target(tenant, 'status'));
    assert.deepEqual(decodePayloadEnvelope(result.response.payload), { from: tenant });
  }
  assert.deepEqual(received, [
    { server: 'alpha', url: '/status', authorization: 'Bearer alpha-token' },
    { server: 'beta', url: '/status', authorization: 'Bearer beta-token' },
  ]);
});

test('cached answers stay with the tenant that asked', async () => {
  received.length = 0;
  const report = async (tenant: string) => {
    const result = await handleInvokeAction({
      ...target(tenant, 'report'),
      input: encodePayloadEnvelope(undefined),
    });
    return decodePayloadEnvelope(result.completedResult.payload);
  };
  for (const tenant of [...TENANTS, ...TENANTS]) {
    assert.deepEqual(await report(tenant), { from: tenant });
  }
  // The second round came from the cache.
  assert.deepEqual(
    received.map((request) => request.server),
    TENANTS,
  );
});
