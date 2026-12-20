import type { CurrentUser } from '@/components/session-provider';

export interface Session {
  /** Whether sign-in is on; null while unknown. */
  login: 'oidc' | 'none' | null;
  user: CurrentUser | null;
}

/**
 * The session as the server sees it; `null` if it cannot tell right now, for
 * example while the backend restarts. That says nothing about the session.
 */
export async function readSession(
  fetcher: typeof fetch = fetch,
): Promise<Session | 'sign-in' | null> {
  const res = await fetcher('/api/me', { cache: 'no-store' }).catch(() => null);
  if (!res || res.status >= 500) {
    return null;
  }
  const body = (await res.json().catch(() => ({}))) as Partial<Session>;
  if (res.status === 401 && body.login === 'oidc') {
    return 'sign-in';
  }
  return {
    login: body.login ?? null,
    user: res.ok ? (body.user ?? null) : null,
  };
}
