import assert from 'node:assert/strict';
import test from 'node:test';

import { NextRequest } from 'next/server';

import { proxy } from '../proxy';
import { isFromOtherOrigin } from './cross-origin';

const from = (headers: Record<string, string>, publicOrigin = '') =>
  isFromOtherOrigin(
    new Headers({ host: 'wotbot.example.com', ...headers }),
    publicOrigin,
  );

test('Sec-Fetch-Site decides where browsers send it', () => {
  assert.equal(from({ 'sec-fetch-site': 'same-origin' }), false);
  for (const site of ['same-site', 'cross-site', 'none'])
    assert.equal(from({ 'sec-fetch-site': site }), true);
});

test('on plain HTTP the origin decides', () => {
  assert.equal(from({ origin: 'http://wotbot.example.com' }), false);
  for (const origin of [
    'http://p1.panels.wotbot.example.com',
    'http://wotbot.example.com:8080',
    'http://chat.example.com',
    'null',
  ])
    assert.equal(from({ origin }), true, origin);
  // Not a browser.
  assert.equal(from({}), false);
});

test('behind a proxy that replaces the host, the public one counts', () => {
  const origin = 'http://public.example.com';
  assert.equal(from({ origin }), true);
  assert.equal(from({ origin }, origin), false);
  assert.equal(
    from({ origin, 'x-forwarded-host': 'public.example.com' }),
    false,
  );
});

test('the proxy refuses such writes, and only writes', async () => {
  const send = (method: string, origin: string) =>
    proxy(
      new NextRequest('http://localhost:3000/api/things', {
        method,
        headers: { host: 'localhost:3000', origin },
      }),
    );
  const panel = 'http://p1.panels.localhost:3000';
  assert.equal((await send('POST', panel)).status, 403);
  assert.equal((await send('POST', 'http://localhost:3000')).status, 200);
  assert.equal((await send('GET', panel)).status, 200);
});
