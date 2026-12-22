import { UI_TENANT } from '@/lib/tenant-routing';
import { NextRequest } from 'next/server';

import { redirectTo, signInFailed } from '@/app/api/auth/redirect';
import {
  getLoginMode,
  loginStateCookie,
  quietSignInCookie,
} from '@/lib/backend-auth';
import { isEmbedPath, quietSignInFailed } from '@/lib/embed';
import { getLocalReturnTo } from '@/lib/return-to';
import { fetchWotbot } from '@/lib/wotbot-backend';

/**
 * Starts a sign-in and sends the browser to the sign-in provider.
 *
 * The attempt's `state` goes into a short-lived cookie as well, and the
 * callback only finishes an attempt whose state this browser holds: nobody
 * can slip their own sign-in into someone else's browser.
 */
export async function startSignIn(req: NextRequest, tenantId: string | null) {
  const fixed = req.headers.get(UI_TENANT);
  if (fixed) {
    if (tenantId === null || (tenantId && tenantId !== fixed))
      return signInFailed('not-allowed');
    tenantId = fixed;
  }
  const returnTo = getLocalReturnTo(
    req.nextUrl.searchParams.get('returnTo') ?? undefined,
    tenantId === null ? '/platform' : '/',
  );
  if ((await getLoginMode()) === 'none') {
    return redirectTo(returnTo);
  }

  if (tenantId !== null && !/^[a-z0-9][a-z0-9_-]{0,62}$/.test(tenantId))
    return signInFailed('not-allowed');
  const res = await fetchWotbot(
    '/api/auth/login',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        return_to: returnTo,
        context: tenantId === null ? 'platform' : 'tenant',
        tenant_id: tenantId,
      }),
    },
    { asServer: true },
  );
  const quiet = req.nextUrl.searchParams.get('quiet') === '1';
  return redirectToProvider(
    req,
    res,
    quiet && isEmbedPath(returnTo) ? returnTo : undefined,
  );
}

/** With `quietReturnTo` the provider may only confirm an existing sign-in. */
export async function redirectToProvider(
  req: NextRequest,
  res: Response,
  quietReturnTo?: string,
) {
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
    if (quietReturnTo) return redirectTo(quietSignInFailed(quietReturnTo));
    return signInFailed(res.status === 403 ? 'not-allowed' : 'unavailable');
  }

  const target = new URL(body.authorization_url);
  if (quietReturnTo) target.searchParams.set('prompt', 'none');
  const response = redirectTo(target.href);
  response.cookies.set({
    ...loginStateCookie(req.headers),
    value: body.state,
    maxAge: typeof body.expires_in === 'number' ? body.expires_in : 600,
  });
  const quietCookie = quietSignInCookie(req.headers);
  if (quietReturnTo) {
    response.cookies.set({ ...quietCookie, value: quietReturnTo, maxAge: 60 });
  } else if (req.cookies.has(quietCookie.name)) {
    response.cookies.delete(quietCookie);
  }
  return response;
}
