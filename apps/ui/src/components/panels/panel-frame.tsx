'use client';

import { memo, useRef, useEffect, useState, type ComponentProps } from 'react';
import { getPanelOrigin } from '@/lib/panel-origin';

import { useWotBridge } from './use-wot-bridge';
import { type WotCapability } from './web-interface-model';
import { cn } from '@/lib/utils';

/**
 * Sandboxed iframe for a generated WoT panel, wired to the capability-enforcing
 * postMessage bridge. Used in the panel library and in embedded views.
 */
export const PanelFrame = memo(function PanelFrame({
  src,
  capabilities,
  title,
  className,
  interactive = true,
  runtimeBase,
  panelId,
}: {
  src: string;
  capabilities: WotCapability[];
  title: string;
  className?: string;
  interactive?: boolean;
  /** Where the bridge sends device calls; an embed token has its own route. */
  runtimeBase?: string;
  /** The saved panel whose rights those calls have. */
  panelId?: string;
}) {
  const iframeRef = useRef<HTMLIFrameElement | null>(null);

  // `allow-same-origin` is only safe while `src` is genuinely another origin.
  // `getPanelOrigin` yields '' before hydration, and a misconfigured host
  // template could collapse to the app's own origin -- either would grant
  // untrusted panel code this origin's cookies, storage and API. Refuse rather
  // than silently downgrade.
  const isCrossOrigin =
    typeof window !== 'undefined' &&
    /^https?:\/\//.test(src) &&
    !src.startsWith(`${window.location.origin}/`);
  const canRunScripts = interactive && isCrossOrigin;

  useWotBridge(iframeRef, capabilities, {
    enabled: canRunScripts,
    runtimeBase,
    panelId,
  });

  return (
    <iframe
      ref={iframeRef}
      className={cn(
        'w-full rounded-lg border border-border/55 bg-background',
        className ?? 'h-[26rem]',
      )}
      // Untrusted, LLM-authored content. `allow-same-origin` is safe here only
      // because `src` points at the panel's own origin (see `panel-origin.ts`):
      // it means "your own origin", which is cross-origin to the app. Without
      // it the frame would be opaque-origin and denied every permission-gated
      // API. Preview frames keep scripts disabled entirely.
      // `xr-spatial-tracking` is what WebXR checks: without it delegated to the
      // frame, `navigator.xr` reports every session mode unsupported and every
      // call logs a permissions-policy violation. Delegating it is not a grant
      // -- entering an immersive session still needs a user gesture and, on
      // most devices, the browser's own consent prompt.
      allow={canRunScripts ? 'camera; microphone; xr-spatial-tracking' : ''}
      sandbox={canRunScripts ? 'allow-scripts allow-same-origin' : ''}
      src={src}
      title={title}
    />
  );
});

/** Session-authorized previews and interactive panels use the same flow. */
export function SavedPanelFrame({
  panelId,
  ...props
}: Omit<
  ComponentProps<typeof PanelFrame>,
  'src' | 'panelId' | 'runtimeBase'
> & { panelId: string }) {
  const path = '/api/panels/' + encodeURIComponent(panelId) + '/render';
  const [frame, setFrame] = useState<{ path: string; src: string }>();
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function load() {
      const response = await fetch(path, { method: 'POST', signal });
      if (!response.ok) throw new Error('Panel unavailable');
      const { ticket } = await response.json();
      if (!signal.aborted)
        setFrame({
          path,
          src:
            getPanelOrigin(panelId) +
            path +
            '?ticket=' +
            encodeURIComponent(ticket),
        });
    }
    void load().catch(() => {
      if (!signal.aborted) setFrame({ path, src: '' });
    });
    return () => controller.abort();
  }, [panelId, path]);
  if (frame?.path !== path) return null;
  if (!frame.src) return <p role="status">Panel unavailable</p>;
  return <PanelFrame {...props} panelId={panelId} src={frame.src} />;
}
