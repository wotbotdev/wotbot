import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';

import {
  createWotSubscriptions,
  type SubscribeOutcome,
} from './wot-subscriptions';

class FakeStream extends EventTarget {
  closed = false;
  constructor(readonly ids: string[]) {
    super();
  }
  close() {
    this.closed = true;
  }
  send(type: string, payload: unknown) {
    this.dispatchEvent(
      new MessageEvent(type, { data: JSON.stringify(payload) }),
    );
  }
}

function setup(t: TestContext) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const streams: FakeStream[] = [];
  const removed: string[] = [];
  const delivered: [string, unknown][] = [];
  const subscriptions = createWotSubscriptions({
    open: (ids) => {
      const stream = new FakeStream(ids);
      streams.push(stream);
      return stream;
    },
    remove: async (id) => {
      removed.push(id);
      return { ok: true };
    },
    deliver: (id, payload) => delivered.push([id, payload.value]),
  });
  return {
    subscriptions,
    streams,
    removed,
    delivered,
    open: () => streams.filter((stream) => !stream.closed),
    end: (id: string) =>
      streams.at(-1)!.send('subscription_ended', { subscriptionId: id }),
    async pass(ms: number) {
      t.mock.timers.tick(ms);
      for (let i = 0; i < 5; i++) await Promise.resolve();
    },
  };
}

function answers(...outcomes: SubscribeOutcome[]) {
  const subscribe = async () => {
    subscribe.calls += 1;
    return outcomes[Math.min(subscribe.calls, outcomes.length) - 1];
  };
  subscribe.calls = 0;
  return subscribe;
}

test('an ended subscription goes on under the ID the panel knows', async (t) => {
  const s = setup(t);
  s.subscriptions.add('a', answers({ ok: true, subscriptionId: 'b' }));
  s.end('a');
  assert.equal(s.open().length, 0); // no reconnecting with a dead ID
  await s.pass(0);
  assert.deepEqual(
    s.open().map((stream) => stream.ids),
    [['b']],
  );
  s.streams.at(-1)!.send('message', { subscriptionId: 'b', value: 21 });
  assert.deepEqual(s.delivered, [['a', 21]]);
  await s.subscriptions.remove('a');
  assert.deepEqual(s.removed, ['b']);
  assert.equal(s.open().length, 0);
});

test('an outage is retried with growing pauses, a refusal is not', async (t) => {
  const s = setup(t);
  const subscribe = answers(
    { ok: false, status: 503 },
    { ok: false },
    { ok: false, status: 404, error: 'Thing not found' },
  );
  const warn = t.mock.method(console, 'warn', () => {});
  s.subscriptions.add('a', subscribe);
  s.end('a');
  await s.pass(0);
  await s.pass(999);
  assert.equal(subscribe.calls, 1);
  await s.pass(1);
  assert.equal(subscribe.calls, 2);
  await s.pass(2000);
  assert.equal(subscribe.calls, 3);
  await s.pass(600_000);
  assert.equal(subscribe.calls, 3);
  assert.equal(warn.mock.callCount(), 1);
});

test('a subscription that keeps ending at once is not renewed in a tight loop', async (t) => {
  const s = setup(t);
  const subscribe = answers({ ok: true, subscriptionId: 'b' });
  s.subscriptions.add('a', subscribe);
  s.end('a');
  await s.pass(0);
  s.end('b');
  await s.pass(0);
  assert.equal(subscribe.calls, 1);
  await s.pass(1000);
  assert.equal(subscribe.calls, 2);
});

test('unsubscribing during a renewal removes the new subscription', async (t) => {
  const s = setup(t);
  let finish!: (outcome: SubscribeOutcome) => void;
  s.subscriptions.add('a', () => new Promise((resolve) => (finish = resolve)));
  s.end('a');
  await s.pass(0);
  await s.subscriptions.remove('a');
  finish({ ok: true, subscriptionId: 'b' });
  await s.pass(0);
  assert.deepEqual(s.removed, ['b']);
  assert.equal(s.open().length, 0);
});

test('panel IDs that share a runtime subscription both get its events', async (t) => {
  const s = setup(t);
  s.subscriptions.add('a', answers({ ok: true, subscriptionId: 'b' }));
  s.end('a');
  s.subscriptions.add('b', answers({ ok: true, subscriptionId: 'c' }));
  await s.pass(0);
  s.streams.at(-1)!.send('message', { subscriptionId: 'b', value: 1 });
  assert.deepEqual(s.delivered, [
    ['a', 1],
    ['b', 1],
  ]);
  await s.subscriptions.remove('a');
  assert.deepEqual(s.removed, []);
  s.subscriptions.close();
  assert.deepEqual(s.removed, ['b']);
});
