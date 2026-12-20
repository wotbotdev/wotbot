import assert from 'node:assert/strict';
import test from 'node:test';

import { readSession } from './session';

const answering = (status: number, body?: unknown) => async () =>
  body === undefined
    ? new Response('<h1>Bad gateway</h1>', { status })
    : Response.json(body, { status });

test('an outage says nothing about the session', async () => {
  assert.equal(await readSession(answering(502)), null);
  assert.equal(
    await readSession(answering(503, { login: null, user: null })),
    null,
  );
  assert.equal(
    await readSession(answering(500, { login: 'oidc', user: null })),
    null,
  );
  assert.equal(
    await readSession(async () => {
      throw new TypeError('Failed to fetch');
    }),
    null,
  );
});

test('the answer of the server replaces the session', async () => {
  const user = { user_id: 'u1', context: 'tenant' };
  assert.deepEqual(await readSession(answering(200, { login: 'oidc', user })), {
    login: 'oidc',
    user,
  });
  assert.equal(
    await readSession(answering(401, { login: 'oidc', user: null })),
    'sign-in',
  );
  // Such as a suspended tenant.
  assert.deepEqual(
    await readSession(answering(403, { login: 'oidc', user: null })),
    { login: 'oidc', user: null },
  );
});
