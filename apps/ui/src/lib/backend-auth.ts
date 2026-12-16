import { cookies } from 'next/headers';

import { getWotbotUrl } from '@/lib/backend-env';

/** HttpOnly cookie holding the browser's WoTBot session token. */
export const SESSION_COOKIE = 'wotbot-session';
/** Short-lived cookie binding a started sign-in to the browser that started it. */
export const LOGIN_STATE_COOKIE = 'wotbot-login-state';

export type LoginMode = 'oidc' | 'none';

const LOGIN_MODE_TTL_MS = 30_000;
let loginModeCache: { mode: LoginMode; expires: number } | null = null;

/**
 * Whether WoTBot requires sign-in, as the backend reports it (cached briefly).
 * `null` when the backend cannot say; callers then act as if sign-in is on.
 */
export async function getLoginMode(): Promise<LoginMode | null> {
  if (loginModeCache && loginModeCache.expires > Date.now()) {
    return loginModeCache.mode;
  }
  try {
    const res = await fetch(`${getWotbotUrl()}/api/auth/config`, {
      cache: 'no-store',
      signal: AbortSignal.timeout(5_000),
    });
    const body = (await res.json().catch(() => null)) as {
      login?: unknown;
    } | null;
    const login = body?.login;
    const mode: LoginMode | null =
      res.ok && (login === 'oidc' || login === 'none') ? login : null;
    if (mode) {
      loginModeCache = { mode, expires: Date.now() + LOGIN_MODE_TTL_MS };
    }
    return mode;
  } catch {
    return null;
  }
}

/** The session token of the browser making the current request, if any. */
export async function sessionToken(): Promise<string | null> {
  try {
    const value = (await cookies()).get(SESSION_COOKIE)?.value;
    return value?.startsWith('wbs_') ? value : null;
  } catch {
    // Outside a request there is no browser.
    return null;
  }
}

/**
 * The Authorization header for a backend call made on the browser's behalf.
 *
 * With sign-in on, the call carries the user's own session, so the backend
 * applies their role and tenant. Without sign-in the UI server acts for
 * everyone with its own credential. When the mode is unknown only a session
 * is sent: the server's credential never stands in for a browser by mistake.
 */
export async function browserAuthorization(
  serverToken: string,
): Promise<string | null> {
  if ((await getLoginMode()) === 'none') {
    return serverToken ? `Bearer ${serverToken}` : null;
  }
  const token = await sessionToken();
  return token ? `Bearer ${token}` : null;
}

/** Whether cookies must be `Secure`: the UI is served over HTTPS. */
export function secureCookiesFor(request: Request): boolean {
  const origin = process.env.PUBLIC_UI_ORIGIN;
  if (origin) {
    return origin.startsWith('https:');
  }
  return new URL(request.url).protocol === 'https:';
}
