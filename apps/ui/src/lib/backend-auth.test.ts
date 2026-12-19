import assert from 'node:assert/strict';
import test from 'node:test';

import { NextRequest } from 'next/server';

import { completeSignIn } from '../app/api/auth/complete';
import { POST as logout } from '../app/api/auth/logout/route';
import { redirectToProvider } from '../app/api/auth/start';

const started = () =>
  Response.json({ authorization_url: 'https://idp.example/auth', state: 'st' });

function request(path: string, headers: Record<string, string> = {}) {
  return new NextRequest('http://ui:3000' + path, { headers });
}

/** Reads a Set-Cookie header into its name, value and lowercase attributes. */
function parse(header: string) {
  const [pair, ...attributes] = header.split('; ');
  const [name, value] = pair.split('=');
  return { name, value, attributes: attributes.map((a) => a.toLowerCase()) };
}

async function signInAndOut(headers: Record<string, string> = {}) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (input) =>
    String(input).endsWith('/api/auth/callback')
      ? Response.json({ session_token: 'wbs_new', return_to: '/' })
      : Response.json({ login: 'oidc' });
  try {
    const start = await redirectToProvider(
      request('/api/auth/login', headers),
      started(),
    );
    const state = parse(start.headers.getSetCookie()[0]);
    const callback = (cookie: string) =>
      completeSignIn(
        request('/api/auth/callback?code=c&state=st', { ...headers, cookie }),
        'legacy',
      );
    const done = await callback(`${state.name}=${state.value}`);
    const out = await logout(request('/api/auth/logout', headers));
    return {
      cookies: [start, done, out].flatMap((response) =>
        response.headers.getSetCookie().map(parse),
      ),
      callback,
    };
  } finally {
    globalThis.fetch = originalFetch;
  }
}

function withOrigin(origin: string | undefined, run: () => Promise<void>) {
  return async () => {
    const original = process.env.PUBLIC_UI_ORIGIN;
    if (origin) process.env.PUBLIC_UI_ORIGIN = origin;
    else delete process.env.PUBLIC_UI_ORIGIN;
    try {
      await run();
    } finally {
      if (original === undefined) delete process.env.PUBLIC_UI_ORIGIN;
      else process.env.PUBLIC_UI_ORIGIN = original;
    }
  };
}

const names = (cookies: { name: string; value: string }[], set: boolean) =>
  cookies
    .filter(({ name, value }) => Boolean(value) === set && !/tenant/.test(name))
    .map(({ name }) => name);

test(
  'over HTTPS no other host can set, and the app can delete, its cookies',
  withOrigin('https://app.example.org', async () => {
    const { cookies, callback } = await signInAndOut();
    const signIn = ['__Host-wotbot-login-state', '__Host-wotbot-session'];
    assert.deepEqual(names(cookies, true), signIn);
    assert.deepEqual(names(cookies, false), signIn);
    for (const { name, attributes } of cookies) {
      if (!name.startsWith('__Host-')) continue;
      // Browsers ignore a `__Host-` cookie, also its deletion, without these.
      assert(attributes.includes('secure'), name);
      assert(attributes.includes('path=/'), name);
      assert(attributes.includes('httponly'), name);
      assert(!attributes.some((a) => a.startsWith('domain')), name);
    }
    // A state a panel planted under the plain name does not count.
    const planted = await callback('wotbot-login-state=st');
    assert.equal(planted.headers.get('location'), '/login?error=expired');
  }),
);

test(
  'without HTTPS the cookies keep their plain names',
  withOrigin('http://localhost:3000', async () => {
    const { cookies } = await signInAndOut();
    const signIn = ['wotbot-login-state', 'wotbot-session'];
    assert.deepEqual(names(cookies, true), signIn);
    assert.deepEqual(names(cookies, false), signIn);
    assert(cookies.every(({ attributes }) => !attributes.includes('secure')));
  }),
);

test(
  'without a configured origin the forwarded scheme decides',
  withOrigin(undefined, async () => {
    const { cookies } = await signInAndOut({ 'x-forwarded-proto': 'https' });
    assert.deepEqual(names(cookies, true), [
      '__Host-wotbot-login-state',
      '__Host-wotbot-session',
    ]);
  }),
);
