import { NextRequest } from 'next/server';

import { redirectTo, signInFailed } from '@/app/api/auth/redirect';
import {
  getLoginMode,
  LOGIN_STATE_COOKIE,
  secureCookiesFor,
} from '@/lib/backend-auth';
import { getLocalReturnTo } from '@/lib/return-to';
import { fetchWotbot } from '@/lib/wotbot-backend';

/**
 * Starts a sign-in and sends the browser to the sign-in provider.
 *
 * The attempt's `state` goes into a short-lived cookie as well, and the
 * callback only finishes an attempt whose state this browser holds: nobody
 * can slip their own sign-in into someone else's browser.
 */
export async function GET(req: NextRequest) {
  const returnTo = getLocalReturnTo(
    req.nextUrl.searchParams.get('returnTo') ?? undefined,
    '/',
  );
  if ((await getLoginMode()) === 'none') {
    return redirectTo(returnTo);
  }

  const res = await fetchWotbot(
    '/api/auth/login',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ return_to: returnTo }),
    },
    { asServer: true },
  );
  const body = (await res.json().catch(() => ({}))) as {
    authorization_url?: unknown;
    state?: unknown;
    expires_in?: unknown;
  };
  if (
    !res.ok ||
    typeof body.authorization_url !== 'string' ||
    typeof body.state !== 'string'
  ) {
    return signInFailed('unavailable');
  }

  const response = redirectTo(body.authorization_url);
  response.cookies.set(LOGIN_STATE_COOKIE, body.state, {
    httpOnly: true,
    sameSite: 'lax',
    secure: secureCookiesFor(req),
    path: '/api/auth',
    maxAge: typeof body.expires_in === 'number' ? body.expires_in : 600,
  });
  return response;
}
