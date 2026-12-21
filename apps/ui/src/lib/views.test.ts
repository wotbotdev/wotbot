import assert from 'node:assert/strict';
import test from 'node:test';

import { fetchWithView, isViewToken, viewPageHeaders } from './views';

const SIGNATURE = 'A'.repeat(43);

test('only well-formed view tokens are passed on', async () => {
  assert.ok(isViewToken(`wbv_eyJhIjoxfQ.${SIGNATURE}`));
  for (const bad of [
    '',
    'wbs_session',
    `wbv_payload.${SIGNATURE.slice(1)}`,
    `wbv_pay/load.${SIGNATURE}`,
    `wbv_payload.${SIGNATURE}?x=1`,
  ]) {
    assert.equal(isViewToken(bad), false, bad);
  }
  const refused = await fetchWithView('../../api/keys', '/api/views/current');
  assert.equal(refused.status, 404);
});

test('views may be framed anywhere unless configured otherwise', () => {
  const saved = process.env.VIEW_FRAME_ANCESTORS;
  try {
    delete process.env.VIEW_FRAME_ANCESTORS;
    const headers = viewPageHeaders();
    assert.equal(headers['Content-Security-Policy'], 'frame-ancestors *');
    assert.equal(headers['Referrer-Policy'], 'no-referrer');
    process.env.VIEW_FRAME_ANCESTORS = "'self' https://chat.example.org";
    assert.equal(
      viewPageHeaders()['Content-Security-Policy'],
      "frame-ancestors 'self' https://chat.example.org",
    );
  } finally {
    if (saved === undefined) delete process.env.VIEW_FRAME_ANCESTORS;
    else process.env.VIEW_FRAME_ANCESTORS = saved;
  }
});
