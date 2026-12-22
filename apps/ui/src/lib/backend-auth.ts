import { cookies, headers } from 'next/headers';

import { getWotbotUrl } from '@/lib/backend-env';

/** Whether cookies must be `Secure`: the UI is served over HTTPS. */
export function secureCookies(request: Headers): boolean {
  const origin = process.env.PUBLIC_UI_ORIGIN;
  if (origin) {
    return origin.startsWith('https:');
  }
  return request.get('x-forwarded-proto')?.includes('https') ?? false;
}

/**
 * Name and attributes of a sign-in cookie, to read, set and delete it with.
 *
 * Panels run generated code on subdomains of the UI, and a subdomain may set
 * cookies for its parent domain: it could put its own session in place of the
 * user's. Over HTTPS the name therefore starts with `__Host-`. Browsers take
 * such a cookie only from the host itself, and only with exactly these
 * attributes; without them they also ignore its deletion.
 */
function signInCookie(name: string, request: Headers) {
  const secure = secureCookies(request);
  return {
    name: secure ? `__Host-${name}` : name,
    httpOnly: true,
    sameSite: 'lax',
    secure,
    path: '/',
  } as const;
}

/** Holds the browser's WoTBot session token. */
export const sessionCookie = (request: Headers) =>
  signInCookie('wotbot-session', request);
/** Short-lived, binds a started sign-in to the browser that started it. */
export const loginStateCookie = (request: Headers) =>
  signInCookie('wotbot-login-state', request);

/** Marks a sign-in that runs in a frame, with the page to go back to. */
export const quietSignInCookie = (request: Headers) =>
  signInCookie('wotbot-quiet-sign-in', request);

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
    const { name } = sessionCookie(await headers());
    const value = (await cookies()).get(name)?.value;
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
