import assert from 'node:assert/strict';
import { after, before, mock, test } from 'node:test';
import axios from 'axios';
import { Redis } from 'ioredis';

import { getWotClient, shutdownWot } from '../runtime/servient.js';
import { closeValkeyClient } from './valkey-client.js';
import {
  ensurePropertyObservation,
  removeSubscription,
  renewSubscription,
  stopExpiredSubscriptions,
  subscriptionStatus,
} from './subscriptions.js';

let stopped = 0;
before(async () => {
  mock.method(axios, 'get', async () => ({
    data: {
      '@context': 'https://www.w3.org/2022/wot/td/v1.1',
      id: 'urn:test:subscription',
      title: 'Subscription',
      security: ['nosec_sc'],
      securityDefinitions: { nosec_sc: { scheme: 'nosec' } },
      properties: {
        temperature: {
          type: 'number',
          observable: true,
          forms: [{ href: 'http://device/temperature', op: ['observeproperty'] }],
        },
      },
    },
  }));
  mock.method(globalThis, 'fetch', async () => Response.json({}));
  mock.method(Redis.prototype, 'connect', async () => undefined);
  mock.method(Redis.prototype, 'xadd', async () => '1-0');
  mock.method(Redis.prototype, 'quit', async () => 'OK');
  const wot = await getWotClient();
  mock.method(wot, 'consume', async () => ({
    observeProperty: async () => ({
      stop: async () => {
        stopped++;
      },
    }),
  }));
});

after(async () => {
  await closeValkeyClient();
  await shutdownWot();
  mock.restoreAll();
});

test('raw namespaces isolate reuse and cancellation from other contexts and existing callers', async () => {
  const target = { thingId: 'urn:test:subscription', affordanceName: 'temperature' };
  const first = await ensurePropertyObservation({ target, subscriptionNamespace: 'mcp-raw:first' });
  const retry = await ensurePropertyObservation({ target, subscriptionNamespace: 'mcp-raw:first' });
  const second = await ensurePropertyObservation({ target, subscriptionNamespace: 'mcp-raw:second' });
  const existing = await ensurePropertyObservation({ target });
  assert.equal(first.subscription.subscriptionId, retry.subscription.subscriptionId);
  assert.notEqual(first.subscription.subscriptionId, second.subscription.subscriptionId);
  assert.notEqual(first.subscription.subscriptionId, existing.subscription.subscriptionId);
  // Allow the asynchronous setup handlers to install their stop functions.
  for (
    let attempt = 0;
    attempt < 100 && subscriptionStatus(first.subscription.subscriptionId).status === 'pending';
    attempt++
  ) {
    await new Promise((resolve) => setTimeout(resolve, 1));
  }
  assert.equal(subscriptionStatus(first.subscription.subscriptionId).status, 'active');
  assert.equal(subscriptionStatus(first.subscription.subscriptionId).thingId, target.thingId);
  assert.equal(subscriptionStatus(first.subscription.subscriptionId).namespace, 'mcp-raw:first');
  assert.equal(subscriptionStatus(existing.subscription.subscriptionId).namespace, '');
  await removeSubscription({ subscriptionId: first.subscription.subscriptionId });
  assert.equal(subscriptionStatus(first.subscription.subscriptionId).exists, false);
  assert.equal(subscriptionStatus(second.subscription.subscriptionId).exists, true);
  assert.equal(subscriptionStatus(existing.subscription.subscriptionId).exists, true);
  assert.equal(stopped, 1);
  await removeSubscription({ subscriptionId: second.subscription.subscriptionId });
  await removeSubscription({ subscriptionId: existing.subscription.subscriptionId });
});

async function waitUntilActive(subscriptionId: string): Promise<void> {
  for (let attempt = 0; attempt < 100 && subscriptionStatus(subscriptionId).status === 'pending'; attempt++) {
    await new Promise((resolve) => setTimeout(resolve, 1));
  }
  assert.equal(subscriptionStatus(subscriptionId).status, 'active');
}

test('idle subscriptions are stopped after their lease; renewing or ensuring again extends it', async () => {
  const target = { thingId: 'urn:test:subscription', affordanceName: 'temperature' };
  const idle = await ensurePropertyObservation({ target, subscriptionNamespace: 'lease:idle' });
  const renewed = await ensurePropertyObservation({ target, subscriptionNamespace: 'lease:renewed' });
  const idleId = idle.subscription.subscriptionId;
  const renewedId = renewed.subscription.subscriptionId;
  await waitUntilActive(idleId);
  await waitUntilActive(renewedId);

  // The default lease is an hour, and callers learn when it ends.
  const expiresAt = Date.parse(idle.subscription.expiresAt);
  assert.ok(Math.abs(expiresAt - (Date.now() + 3600_000)) < 60_000);
  assert.equal(subscriptionStatus(idleId).expiresAt, idle.subscription.expiresAt);

  const stoppedBefore = stopped;
  assert.equal(await stopExpiredSubscriptions(Date.now()), 0);
  assert.equal(subscriptionStatus(idleId).exists, true);

  // Half an hour later one is renewed; another half hour later only the other lapses.
  const halfHourLater = Date.now() + 1800_000;
  mock.timers.enable({ apis: ['Date'], now: halfHourLater });
  try {
    assert.equal(renewSubscription(renewedId).renewed, true);
    assert.equal(renewSubscription('no-such-subscription').renewed, false);
    assert.equal(await stopExpiredSubscriptions(halfHourLater + 1800_000), 1);
  } finally {
    mock.timers.reset();
  }
  assert.equal(subscriptionStatus(idleId).exists, false);
  assert.equal(subscriptionStatus(renewedId).exists, true);
  assert.equal(stopped, stoppedBefore + 1);

  // Ensuring the same subscription again also extends its lease.
  const again = await ensurePropertyObservation({ target, subscriptionNamespace: 'lease:renewed' });
  assert.equal(again.created, false);
  assert.ok(Date.parse(again.subscription.expiresAt) >= Date.parse(subscriptionStatus(renewedId).expiresAt!) - 1);
  await removeSubscription({ subscriptionId: renewedId });
});
