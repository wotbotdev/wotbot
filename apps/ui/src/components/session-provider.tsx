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

import { signInHref, UNAUTHORIZED_EVENT } from '@/lib/sign-in';

export interface CurrentUser {
  user_id: string;
  email: string | null;
  preferred_username: string | null;
  scopes: string[];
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
  can: (scope: string) => boolean;
}

const SessionContext = createContext<SessionContextValue>({
  login: null,
  user: null,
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
      // Unreachable backend: keep what is known, or let the app load.
      setSession((prev) => next ?? prev ?? { login: null, user: null });
    });
  }, []);

  useEffect(() => {
    refresh();
    const onUnauthorized = () => refresh();
    const onVisible = () => {
      if (document.visibilityState === 'visible') refresh();
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [refresh]);

  const scopes = session?.user?.scopes;
  const can = useCallback(
    (scope: string) => (scopes ? scopes.includes(scope) : true),
    [scopes],
  );

  // Until the first answer, render nothing: with sign-in on, pages would
  // otherwise fire requests that can only fail.
  if (session === null && !publicPage) {
    return null;
  }

  return (
    <SessionContext.Provider
      value={{
        login: session?.login ?? null,
        user: session?.user ?? null,
        can,
      }}
    >
      {children}
    </SessionContext.Provider>
  );
}
