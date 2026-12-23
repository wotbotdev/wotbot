import { NextRequest } from 'next/server';

import { PANEL_CSP } from '@/lib/panel-csp';
import { isPanelHostname } from '@/lib/panel-origin';
import { fetchWithView } from '@/lib/views';

type RouteContext = { params: Promise<{ token: string }> };

// A chart view as a standalone document. Its figure is model-made data, so it
// is served only on the view's own panel host, under the panel policy, never
// on the app's origin.
export async function GET(req: NextRequest, context: RouteContext) {
  const host = req.headers.get('host') ?? req.nextUrl.hostname;
  if (!isPanelHostname(host.split(':')[0].toLowerCase())) {
    return new Response('Not found', { status: 404 });
  }
  const { token } = await context.params;
  const res = await fetchWithView(token, '/api/views/document');
  // Generated scripts must never run with the long-lived bearer in their URL.
  // Shared panels use the isolated render route and a short-lived ticket.
  if (res.headers.get('x-wotbot-document') === 'panel') {
    // Not body.cancel(): Next.js keeps a copy of the stream, so it never ends.
    await res.arrayBuffer();
    return new Response('Not found', { status: 404 });
  }
  if (!res.ok) {
    return new Response('View not found', { status: res.status });
  }
  return new Response(await res.text(), {
    headers: {
      'content-type': 'text/html; charset=utf-8',
      'cache-control': 'private, no-store, max-age=0',
      'x-content-type-options': 'nosniff',
      'referrer-policy': 'no-referrer',
      'content-security-policy': PANEL_CSP,
    },
  });
}
