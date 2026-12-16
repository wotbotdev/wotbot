import { NextRequest } from 'next/server';

import { fetchWotbot } from '@/lib/wotbot-backend';
import { wotFetch } from '@/lib/wot-api';
import { PANEL_CSP } from '@/lib/panel-csp';
import { isPanelHostname } from '@/lib/panel-origin';

type RouteContext = { params: Promise<{ id: string }> };

// Serves the wrapped HTML document for a pinned panel into the sandboxed iframe.
// Same CSP as ephemeral panels: CDN loads allowed, all data egress blocked.
export async function GET(req: NextRequest, context: RouteContext) {
  const { id } = await context.params;
  // A panel host is an origin of its own and never carries the app's session
  // cookie, so it renders as the UI server; `proxy.ts` only lets it load its
  // own panel, whose ID is random. Anywhere else the browser's session counts.
  const host = req.headers.get('host') ?? req.nextUrl.hostname;
  const path = '/panels/' + encodeURIComponent(id) + '/render';
  const res = isPanelHostname(host.split(':')[0].toLowerCase())
    ? await fetchWotbot('/api/internal' + path, {}, { asServer: true })
    : await wotFetch(path);
  if (!res.ok) {
    return new Response('Panel not found', { status: res.status });
  }

  const body = await res.text();
  return new Response(body, {
    headers: {
      'content-type': 'text/html; charset=utf-8',
      'cache-control': 'private, no-store, max-age=0',
      'x-content-type-options': 'nosniff',
      'content-security-policy': PANEL_CSP,
    },
  });
}
