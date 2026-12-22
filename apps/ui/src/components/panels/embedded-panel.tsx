'use client';

import { ExternalLink } from 'lucide-react';
import { useEffect, useState } from 'react';

import { EmbeddedSignIn, Message } from '@/components/embedded-sign-in';
import { SavedPanelFrame } from '@/components/panels/panel-frame';
import { embedPath } from '@/lib/embed';
import { fetchPanel, type PanelRecord } from '@/lib/panels-api';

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
  return (
    <EmbeddedSignIn
      own={embedPath(panelId, tenantId)}
      signInTo={`/panels?panelId=${panelId}`}
      signInTried={signInTried}
      tenantId={tenantId}
      text="Sign in to WoTBot to open this panel."
    >
      {(user) => (
        <OwnPanel
          key={panelId}
          name={user.preferred_username || user.email || ''}
          panelId={panelId}
        />
      )}
    </EmbeddedSignIn>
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
