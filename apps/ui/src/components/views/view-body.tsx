'use client';

import { ExternalLink } from 'lucide-react';
import { useSyncExternalStore } from 'react';

import { PanelFrame } from '@/components/panels/panel-frame';
import { getPanelOrigin } from '@/lib/panel-origin';
import type { ViewDescription } from '@/lib/views';

const noSubscription = () => () => {};

/**
 * The full-page body of a view link: the panel, chart or picture across the
 * whole page, with only a title bar. No editor tools, no navigation: it is
 * made to be shown inside other sites as much as on its own.
 */
export function ViewBody({
  token,
  view,
  ticket,
}: {
  token: string;
  view: ViewDescription;
  ticket?: string;
}) {
  // Panel origins derive from the page's location, known only after hydration.
  const ready = useSyncExternalStore(
    noSubscription,
    () => true,
    () => false,
  );

  const encoded = encodeURIComponent(token);
  return (
    <main className="flex h-full flex-col bg-background">
      <header className="flex h-10 shrink-0 items-center gap-3 border-b border-border/60 px-3">
        <h1 className="min-w-0 truncate text-sm font-medium">{view.title}</h1>
        {view.kind === 'panel' && !view.panel?.canOperate ? (
          <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">
            Read only
          </span>
        ) : null}
        <span className="flex-1" />
        {view.openUrl ? (
          <a
            className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
            href={view.openUrl}
            rel="noopener noreferrer"
            target="_blank"
          >
            Open in WoTBot
            <ExternalLink className="size-3" />
          </a>
        ) : null}
      </header>
      <div className="min-h-0 flex-1">
        {!ready ? null : view.kind === 'panel' && view.panel && ticket ? (
          <PanelFrame
            capabilities={view.panel.capabilities}
            className="h-full rounded-none border-0"
            runtimeBase={`/api/views/${encoded}/runtime`}
            src={`${getPanelOrigin(view.panel.id)}/api/panels/${encodeURIComponent(view.panel.id)}/render?ticket=${ticket}`}
            title={view.title}
          />
        ) : view.kind === 'plotly' ? (
          <PanelFrame
            capabilities={[]}
            className="h-full rounded-none border-0"
            src={`${getPanelOrigin(token)}/api/views/${encoded}/document`}
            title={view.title}
          />
        ) : (
          <div className="flex h-full items-center justify-center overflow-auto p-2">
            {/* eslint-disable-next-line @next/next/no-img-element -- a private, uncached picture */}
            <img
              alt={view.title}
              className="max-h-full max-w-full object-contain"
              src={`/api/views/${encoded}/content`}
            />
          </div>
        )}
      </div>
    </main>
  );
}
