'use client';

import { ExternalLink } from 'lucide-react';
import { useEffect } from 'react';

import { type CurrentUser, useSession } from '@/components/session-provider';
import { Button } from '@/components/ui/button';
import { quietSignInHref } from '@/lib/embed';
import { readSession } from '@/lib/session';
import { signInHref } from '@/lib/sign-in';

const SIGN_IN_POLL_MS = 2000;

/**
 * One frame after the other: a page may show several, and the sign-ins of one
 * browser share their cookies, so that a frame could end up with the page of
 * another. The lock is held until this document is gone, which is after all
 * redirects. The next frame then finds the session and only loads again.
 */
function signInQuietly(own: string, tenantId: string): () => void {
  let cancelled = false;
  async function start() {
    const session = await readSession().catch(() => null);
    if (cancelled) return;
    const signedIn = session && session !== 'sign-in' && session.user;
    window.location.replace(signedIn ? own : quietSignInHref(own, tenantId));
    await new Promise(() => {});
  }
  // Browsers offer locks on HTTPS and localhost only.
  if (navigator.locks) void navigator.locks.request('quiet-sign-in', start);
  else void start();
  return () => {
    cancelled = true;
  };
}

/** Signs the visitor of an embedded page in, without a question if possible. */
export function EmbeddedSignIn({
  own,
  tenantId,
  signInTried,
  text,
  signInTo,
  children,
}: {
  /** The address of the embedded page itself. */
  own: string;
  tenantId?: string;
  signInTried: boolean;
  text: string;
  /** Where the tab that signs in ends up. */
  signInTo: string;
  children: (user: CurrentUser) => React.ReactNode;
}) {
  const { login, user } = useSession();
  const signedOut = login === 'oidc' && !user;
  const quiet = signedOut && Boolean(tenantId) && !signInTried;

  useEffect(() => {
    if (quiet && tenantId) return signInQuietly(own, tenantId);
  }, [quiet, own, tenantId]);

  // The sign-in happens in a tab of its own. Go on here once it is done.
  useEffect(() => {
    if (!signedOut || quiet) return;
    const timer = window.setInterval(() => {
      void readSession().then((session) => {
        if (session !== 'sign-in' && session?.user) {
          window.location.replace(own);
        }
      });
    }, SIGN_IN_POLL_MS);
    return () => window.clearInterval(timer);
  }, [signedOut, quiet, own]);

  if (signedOut && !quiet) {
    return (
      <Message text={text}>
        <Button asChild>
          <a
            href={signInHref(signInTo, tenantId)}
            rel="noopener"
            target="_blank"
          >
            Sign in
            <ExternalLink className="size-4" />
          </a>
        </Button>
      </Message>
    );
  }
  return user ? children(user) : null;
}

/** All an embedded page has to say. */
export function Message({
  text,
  children,
}: {
  text: string;
  children?: React.ReactNode;
}) {
  return (
    <main className="flex h-full flex-col items-center justify-center gap-4 p-8 text-center">
      <p className="max-w-md text-sm text-muted-foreground">{text}</p>
      {children}
    </main>
  );
}
