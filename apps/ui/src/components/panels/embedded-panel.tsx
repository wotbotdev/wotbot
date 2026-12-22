'use client';

import { ExternalLink } from 'lucide-react';
import { useEffect, useState } from 'react';

import { SavedPanelFrame } from '@/components/panels/panel-frame';
import { useSession } from '@/components/session-provider';
import { Button } from '@/components/ui/button';
import { embedPath, quietSignInHref } from '@/lib/embed';
import { fetchPanel, type PanelRecord } from '@/lib/panels-api';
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

/** A panel for another site's page, with the visitor's own sign-in. */
export function EmbeddedPanel({
  panelId,
  tenantId,
  signInTried,
}: {
  panelId: string;
  tenantId?: string;
  signInTried: boolean;
}) {
  const { login, user } = useSession();
  const signedOut = login === 'oidc' && !user;
  const quiet = signedOut && Boolean(tenantId) && !signInTried;
  const own = embedPath(panelId, tenantId);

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
      <Message text="Sign in to WoTBot to open this panel.">
        <Button asChild>
          <a
            href={signInHref(`/panels?panelId=${panelId}`, tenantId)}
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
  if (!user) return null;
  return (
    <OwnPanel
      key={panelId}
      name={user.preferred_username || user.email || ''}
      panelId={panelId}
    />
  );
}

function OwnPanel({ panelId, name }: { panelId: string; name: string }) {
  const [panel, setPanel] = useState<PanelRecord | null>();
  useEffect(() => {
    let current = true;
    fetchPanel(panelId)
      .then((found) => current && setPanel(found))
      .catch(() => current && setPanel(null));
    return () => {
      current = false;
    };
  }, [panelId]);

  if (panel === undefined) return null;
  if (panel === null) {
    return (
      <Message
        text={`This panel is not available to ${name || 'you'}. It may have been deleted, or it is not shared with you.`}
      />
    );
  }
  return (
    <main className="flex h-full flex-col bg-background">
      <header className="flex h-10 shrink-0 items-center gap-3 border-b border-border/60 px-3">
        <h1 className="min-w-0 truncate text-sm font-medium">{panel.title}</h1>
        <span className="flex-1" />
        <span className="truncate text-xs text-muted-foreground">
          Signed in as {name}
        </span>
        <a
          className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
          href={`/panels?panelId=${encodeURIComponent(panelId)}`}
          rel="noopener"
          target="_blank"
        >
          Open in WoTBot
          <ExternalLink className="size-3" />
        </a>
      </header>
      <SavedPanelFrame
        capabilities={panel.capabilities}
        className="h-auto min-h-0 flex-1 rounded-none border-0"
        panelId={panelId}
        title={panel.title}
      />
    </main>
  );
}

function Message({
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
