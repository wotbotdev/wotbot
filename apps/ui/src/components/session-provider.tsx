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

import { isEmbedPath } from '@/lib/embed';
import { readSession, type Session } from '@/lib/session';
import { sessionRedirect } from '@/lib/tenant-selection';
import { signInHref, UNAUTHORIZED_EVENT } from '@/lib/sign-in';

export type TenantFeature =
  | 'external_discovery'
  | 'thing_operations'
  | 'code_execution'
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
  /** Their API keys pause after so many days without a sign-in. */
  pause_after_days?: number | null;
  /** The groups whose Things they manage, if not every Thing of the tenant. */
  administers?: { id: string; name: string }[];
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

/**
 * View links (`/v/<token>`): their token is the only credential. They are
 * often shown inside other sites, where this site's cookies are not sent, so
 * they neither read a session nor send anyone to sign in.
 */
function isViewPath(pathname: string | null): boolean {
  return pathname?.startsWith('/v/') ?? false;
}

/** Pages that must load without a session. Embedded panels sign in themselves. */
function isPublicPath(pathname: string | null): boolean {
  return pathname === '/login' || isViewPath(pathname) || isEmbedPath(pathname);
}

function currentLocation(): string {
  return `${window.location.pathname}${window.location.search}`;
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
  const tenant = useRef<string | null>(null);

  const refresh = useCallback(() => {
    if (isViewPath(window.location.pathname)) return;
    void readSession().then((next) => {
      if (next === 'sign-in') {
        if (!isPublicPath(window.location.pathname) && !redirecting.current) {
          redirecting.current = true;
          window.location.assign(signInHref(currentLocation(), tenant.current));
          return;
        }
        setSession({ login: 'oidc', user: null });
        return;
      }
      if (next?.user) tenant.current = next.user.tenant_id;
      // Keep an established session, and what the page holds, through an outage.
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
