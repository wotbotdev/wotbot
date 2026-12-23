import { NextRequest } from 'next/server';

import { fetchWotbot } from '@/lib/wotbot-backend';
import { wotFetch } from '@/lib/wot-api';
import { PANEL_CSP } from '@/lib/panel-csp';
import { isPanelHostname, toPanelLabel } from '@/lib/panel-origin';
import { panelTicket, readPanelTicket } from '@/lib/panel-ticket';
import { fetchWithView } from '@/lib/views';
import { sessionToken } from '@/lib/backend-auth';
import { tenantHeaders } from '@/lib/tenant';
import { TENANT_HEADER } from '@/lib/tenant-selection';

type RouteContext = { params: Promise<{ id: string }> };

function hostname(req: NextRequest) {
  return (req.headers.get('host') ?? req.nextUrl.hostname)
    .split(':')[0]
    .toLowerCase();
}

// Only the app origin carries the signed-in session or development workspace.
// Check this browser's access before granting the isolated host one document.
export async function POST(req: NextRequest, context: RouteContext) {
  const { id } = await context.params;
  if (
    !/^[a-zA-Z0-9_-]+$/.test(id) ||
    isPanelHostname(hostname(req)) ||
    (!(await sessionToken()) && !(await tenantHeaders())[TENANT_HEADER])
  ) {
    return new Response('Sign in required', { status: 401 });
  }
  const access = await wotFetch('/panels/' + encodeURIComponent(id), {
    cache: 'no-store',
  });
  // Not body.cancel(): Next.js keeps a copy of the stream, so it never ends.
  await access.arrayBuffer();
  if (!access.ok)
    return new Response('Panel not found', { status: access.status });
  return Response.json(
    { ticket: panelTicket(id) },
    { headers: { 'cache-control': 'private, no-store' } },
  );
}

export async function GET(req: NextRequest, context: RouteContext) {
  const { id } = await context.params;
  const host = hostname(req);
  const grant = readPanelTicket(id, req.nextUrl.searchParams.get('ticket'));
  if (
    !grant ||
    !isPanelHostname(host) ||
    host.split('.')[0] !== toPanelLabel(id)
  ) {
    return new Response('Not found', { status: 404 });
  }
  // Shared views always revalidate the original bearer on the backend, even
  // if the ticket was issued before a revocation or a policy change.
  const res =
    grant.viewToken !== null
      ? await fetchWithView(grant.viewToken, '/api/views/document')
      : await fetchWotbot(
          '/api/internal/panels/' + encodeURIComponent(id) + '/render',
          {},
          { asServer: true },
        );
  if (!res.ok) {
    return new Response('Panel not found', { status: res.status });
  }

  const body = await res.text();
  return new Response(body, {
    headers: {
      'content-type': 'text/html; charset=utf-8',
      'cache-control': 'private, no-store, max-age=0',
      'x-content-type-options': 'nosniff',
      // OpenStreetMap refuses tiles to pages that do not say where they are.
      // The host names the panel, which opens it to nobody. The ticket in the
      // address is never sent. Views stay silent: their link is their access.
      'referrer-policy':
        grant.viewToken === null ? 'strict-origin' : 'no-referrer',
      'content-security-policy': PANEL_CSP,
    },
  });
}
