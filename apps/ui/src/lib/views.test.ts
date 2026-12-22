import assert from 'node:assert/strict';
import test from 'node:test';
import { NextRequest } from 'next/server';
import {
  GET as render,
  POST as requestTicket,
} from '../app/api/panels/[id]/render/route';
import { toPanelLabel } from './panel-origin';

import { panelTicket, readPanelTicket } from './panel-ticket';
import { frameAncestors } from './embed';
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
    assert.equal(frameAncestors('/v/wbv_x.y'), '*');
    assert.equal(viewPageHeaders()['Referrer-Policy'], 'no-referrer');
    process.env.VIEW_FRAME_ANCESTORS = "'self' https://chat.example.org";
    assert.equal(
      frameAncestors('/v/wbv_x.y'),
      "'self' https://chat.example.org",
    );
  } finally {
    if (saved === undefined) delete process.env.VIEW_FRAME_ANCESTORS;
    else process.env.VIEW_FRAME_ANCESTORS = saved;
  }
});

test('panel tickets require the right panel, signing key and time window', (t) => {
  const prior = process.env.INTERNAL_API_KEY;
  t.after(() => {
    if (prior === undefined) delete process.env.INTERNAL_API_KEY;
    else process.env.INTERNAL_API_KEY = prior;
  });
  process.env.INTERNAL_API_KEY = 'test-ui-server-key';
  t.mock.timers.enable({ apis: ['Date'], now: 100 });
  const token = 'wbv_payload.' + SIGNATURE;
  const shared = panelTicket('panel1', token);
  const admin = panelTicket('panel1');
  assert.ok(!shared.includes(token));
  assert.deepEqual(readPanelTicket('panel1', shared), { viewToken: token });
  assert.deepEqual(readPanelTicket('panel1', admin), { viewToken: null });
  assert.equal(readPanelTicket('panel1', null), null);
  assert.equal(readPanelTicket('panel1', token), null);
  assert.equal(readPanelTicket('panel2', admin), null);
  assert.equal(readPanelTicket('panel1', shared.slice(1)), null);
  t.mock.timers.tick(60_000);
  assert.equal(readPanelTicket('panel1', shared), null);
  assert.equal(readPanelTicket('panel1', admin), null);
  const renewed = panelTicket('panel1', token);
  process.env.INTERNAL_API_KEY = 'another-key';
  assert.equal(readPanelTicket('panel1', renewed), null);
});

test('the isolated panel host rejects plain IDs and rechecks the view bearer on every load', async (t) => {
  const prior = process.env.INTERNAL_API_KEY;
  const template = process.env.PANEL_HOST_TEMPLATE;
  delete process.env.PANEL_HOST_TEMPLATE;
  process.env.INTERNAL_API_KEY = 'test-ui-server-key';
  t.after(() => {
    if (prior === undefined) delete process.env.INTERNAL_API_KEY;
    else process.env.INTERNAL_API_KEY = prior;
    if (template === undefined) delete process.env.PANEL_HOST_TEMPLATE;
    else process.env.PANEL_HOST_TEMPLATE = template;
  });
  const id = 'panel1';
  const context = { params: Promise.resolve({ id }) };
  const token = 'wbv_payload.' + SIGNATURE;
  const url =
    'http://' +
    toPanelLabel(id) +
    '.panels.localhost/api/panels/' +
    id +
    '/render';
  const ticket = panelTicket(id, token);
  const request = () => new NextRequest(url + '?ticket=' + ticket);
  let revoked = false;
  const backend = t.mock.method(
    globalThis,
    'fetch',
    async (path: string, init: RequestInit) => {
      if (path.endsWith('/render')) return new Response('<p>own</p>');
      assert.ok(path.endsWith('/api/views/document'));
      assert.equal(
        new Headers(init.headers).get('authorization'),
        'Bearer ' + token,
      );
      return revoked
        ? new Response('revoked', { status: 401 })
        : new Response('<p>ok</p>');
    },
  );
  assert.equal((await render(new NextRequest(url), context)).status, 404);
  assert.equal(
    (await requestTicket(new NextRequest(url, { method: 'POST' }), context))
      .status,
    401,
  );
  assert.equal(
    (
      await render(
        new NextRequest(
          url.replace(toPanelLabel(id), 'other') + '?ticket=' + ticket,
        ),
        context,
      )
    ).status,
    404,
  );
  assert.equal(backend.mock.callCount(), 0);
  const initial = await render(request(), context);
  assert.equal(initial.status, 200);
  assert.equal(await initial.text(), '<p>ok</p>');
  assert.equal(initial.headers.get('referrer-policy'), 'no-referrer');
  // A person's own panel names its host, or map tiles are refused.
  const own = await render(
    new NextRequest(url + '?ticket=' + panelTicket(id)),
    context,
  );
  assert.equal(own.headers.get('referrer-policy'), 'strict-origin');
  revoked = true;
  assert.equal((await render(request(), context)).status, 401);
  assert.equal(backend.mock.callCount(), 3);
});
