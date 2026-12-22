import assert from 'node:assert/strict';
import test from 'node:test';

import { NextRequest } from 'next/server';

import { completeSignIn } from '../app/api/auth/complete';
import { redirectToProvider } from '../app/api/auth/start';
import { proxy } from '../proxy';
import { embedPath, frameAncestors, quietSignInHref, sharePath } from './embed';
import { panelFrameSource } from './panel-origin';
import { EVERYONE, panelShares, shareKey } from './panel-shares';

const OWN = '/embed/panels/p1?tenant=alpha';

function request(path: string, cookie = '') {
  return new NextRequest('http://localhost:3000' + path, {
    headers: { cookie, host: 'localhost:3000' },
  });
}

const provider = () =>
  Response.json({
    authorization_url: 'https://idp.example/auth?client_id=c',
    state: 'st',
  });

const locationOf = (response: Response) => response.headers.get('location');

test('a quiet sign-in never shows a page of the provider', async () => {
  assert.equal(embedPath('p1', 'alpha'), OWN);
  assert.match(quietSignInHref(OWN, 'alpha'), /quiet=1&tenant=alpha/);
  const quiet = await redirectToProvider(
    request('/api/auth/login'),
    provider(),
    OWN,
  );
  assert.match(locationOf(quiet) ?? '', /[?&]prompt=none/);
  const usual = await redirectToProvider(
    request('/api/auth/login'),
    provider(),
  );
  assert.doesNotMatch(locationOf(usual) ?? '', /prompt/);
  // A frame cannot show the sign-in page either, whatever went wrong.
  const down = await redirectToProvider(
    request('/api/auth/login'),
    new Response('{}', { status: 503 }),
    OWN,
  );
  assert.equal(locationOf(down), OWN + '&signIn=failed');
});

test('a refused quiet sign-in returns to the embedded page only', async () => {
  const refused = '/api/auth/callback?error=login_required&state=st';
  const back = async (returnTo: string) =>
    locationOf(
      await completeSignIn(
        request(
          refused,
          'wotbot-quiet-sign-in=' + encodeURIComponent(returnTo),
        ),
        'legacy',
      ),
    );
  const sharing = sharePath({ kind: 'thing', id: 'urn:a&b=1' }, 'alpha');
  assert.equal(sharing, '/embed/share?thing=urn%3Aa%26b%3D1&tenant=alpha');
  assert.equal(await back(OWN), OWN + '&signIn=failed');
  assert.equal(await back(sharing), sharing + '&signIn=failed');
  for (const other of ['/things', 'https://evil.example/embed/x', '//evil']) {
    assert.match((await back(other)) ?? '', /^\/login\?error=/, other);
  }
});

test('only configured sites may frame a panel page, and nothing else', () => {
  const saved = process.env.EMBED_FRAME_ANCESTORS;
  try {
    delete process.env.EMBED_FRAME_ANCESTORS;
    assert.equal(frameAncestors(OWN), "'self'");
    process.env.EMBED_FRAME_ANCESTORS = 'https://chat.example.org';
    assert.equal(frameAncestors(OWN), "'self' https://chat.example.org");
    assert.equal(frameAncestors('/panels'), "'self'");
  } finally {
    if (saved === undefined) delete process.env.EMBED_FRAME_ANCESTORS;
    else process.env.EMBED_FRAME_ANCESTORS = saved;
  }
});

test('every app page keeps its frames on panel hosts', async () => {
  for (const path of ['/panels', OWN, '/v/wbv_x.y']) {
    const policy = (await proxy(request(path))).headers.get(
      'content-security-policy',
    );
    assert.match(policy ?? '', /; frame-src \*\.panels\.localhost:3000$/, path);
  }
  assert.equal(
    panelFrameSource('app.example.org', '{key}.panels.example.org'),
    '*.panels.example.org',
  );
});

test('shares keep whom they are for and what they include', () => {
  const shares = [
    { user_id: 'mia', group_id: null },
    { user_id: null, group_id: 'g:1' },
    { user_id: null, group_id: null },
  ];
  const keys = shares.map(shareKey);
  assert.equal(new Set(keys).size, 3);
  assert.deepEqual(
    panelShares(new Map(keys.map((key) => [key, 'view'])), new Set([EVERYONE])),
    shares.map((share, index) => ({
      ...share,
      level: 'view',
      include_things: index === 2,
    })),
  );
});
