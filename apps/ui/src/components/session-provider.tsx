'use client';

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from 'react';
import { usePathname } from 'next/navigation';

import { sessionRedirect } from '@/lib/tenant-selection';
import { signInHref, UNAUTHORIZED_EVENT } from '@/lib/sign-in';

export type TenantFeature =
  | 'external_discovery'
  | 'thing_operations'
  | 'code_execution'
  | 'automation'
  | 'virtual_things'
  | 'panels';

export interface CurrentUser {
  features?: Partial<Record<TenantFeature, boolean>>;
  user_id: string;
  email: string | null;
  preferred_username: string | null;
  scopes: string[];
  context: 'platform' | 'tenant';
  tenant_title: string | null;
  tenant_id: string | null;
  auth_type: string;
  role: string | null;
}

interface Session {
  /** Whether sign-in is on; null while unknown. */
  login: 'oidc' | 'none' | null;
  user: CurrentUser | null;
}

interface SessionContextValue extends Session {
  /**
   * Whether the user may do what `scope` grants. Optimistic while the user is
   * unknown: the backend decides either way, the UI only hides what it can.
   */
  enabled: (feature: TenantFeature) => boolean;
  can: (scope: string) => boolean;
}

const SessionContext = createContext<SessionContextValue>({
  login: null,
  user: null,
  enabled: () => true,
  can: () => true,
});

export function useSession(): SessionContextValue {
  return useContext(SessionContext);
}

/** Pages that must load without a session. */
function isPublicPath(pathname: string | null): boolean {
  return pathname === '/login';
}

function currentLocation(): string {
  return `${window.location.pathname}${window.location.search}`;
}

/** The session as the server sees it; `null` if it cannot be asked. */
async function readSession(): Promise<Session | 'sign-in' | null> {
  const res = await fetch('/api/me', { cache: 'no-store' }).catch(() => null);
  if (!res) {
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

/**
 * Knows who is signed in and sends the browser to sign in when needed: on
 * load, when the backend turns a request down as unauthenticated, and when the
 * tab comes back into view (a session may have ended meanwhile).
 */
export function SessionProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const publicPage = isPublicPath(pathname);
  const [session, setSession] = useState<Session | null>(null);
  const redirecting = useRef(false);

  const refresh = useCallback(() => {
    void readSession().then((next) => {
      if (next === 'sign-in') {
        if (!isPublicPath(window.location.pathname) && !redirecting.current) {
          redirecting.current = true;
          window.location.assign(signInHref(currentLocation()));
          return;
        }
        setSession({ login: 'oidc', user: null });
        return;
      }
      // Preserve an established session on a transient connection failure.
      setSession((prev) => next ?? prev ?? { login: null, user: null });
    });
  }, []);

  useEffect(() => {
    refresh();
    const onUnauthorized = () => refresh();
    const onVisible = () => {
      if (document.visibilityState === 'visible') refresh();
    };
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') refresh();
    }, 30000);
    window.addEventListener('tenant-settings-changed', refresh);
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('tenant-settings-changed', refresh);
      window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [refresh]);

  const scopes = session?.user?.scopes;
  const can = useCallback(
    (scope: string) =>
      scopes ? scopes.includes(scope) : scope !== 'platform:manage',
    [scopes],
  );

  const user = session?.user;
  const redirect = sessionRedirect(pathname, user?.context);
  useEffect(() => {
    if (redirect) window.location.replace(redirect);
  }, [redirect]);

  if (!publicPage) {
    if (!session || redirect) return null;
    if (!user || !['tenant', 'platform'].includes(user.context)) {
      return (
        <main className="mx-auto max-w-lg p-8">
          <p role="alert">Your session is unavailable.</p>
          <button className="mt-4 underline" onClick={refresh}>
            Try again
          </button>
        </main>
      );
    }
  }

  return (
    <SessionContext.Provider
      key={JSON.stringify([user?.user_id, user?.tenant_id, session?.login])}
      value={{
        login: session?.login ?? null,
        user: session?.user ?? null,
        can,
        enabled: (feature) => session?.user?.features?.[feature] !== false,
      }}
    >
      {children}
    </SessionContext.Provider>
  );
}
