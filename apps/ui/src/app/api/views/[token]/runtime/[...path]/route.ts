import { NextRequest, NextResponse } from 'next/server';

import { fetchWithView } from '@/lib/views';

type RouteContext = { params: Promise<{ token: string; path: string[] }> };

// A view page's device calls: the panel's bridge, with the view's token as
// the credential. The backend limits it to the panel's Things and operations.
// Only the view page itself may call these, never another origin or a panel.
function isCrossOrigin(req: NextRequest): boolean {
  if (req.headers.get('origin') === 'null') return true;
  const site = req.headers.get('sec-fetch-site');
  return Boolean(site && site !== 'same-origin');
}

function runtimePath(path: string[]): string {
  return `/api/wot/runtime/${path.map(encodeURIComponent).join('/')}`;
}

function rejected() {
  return NextResponse.json(
    { detail: 'Cross-origin request rejected' },
    { status: 403 },
  );
}

export async function POST(req: NextRequest, context: RouteContext) {
  if (isCrossOrigin(req)) return rejected();
  const { token, path } = await context.params;
  const session = req.nextUrl.searchParams.get('view_session');
  const query = session ? '?view_session=' + encodeURIComponent(session) : '';
  const res = await fetchWithView(token, runtimePath(path) + query, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: await req.text(),
  });
  return NextResponse.json(await res.json().catch(() => ({})), {
    status: res.status,
  });
}

export async function GET(req: NextRequest, context: RouteContext) {
  if (isCrossOrigin(req)) return rejected();
  const { token, path } = await context.params;
  const query = req.nextUrl.searchParams.toString();
  const res = await fetchWithView(
    token,
    `${runtimePath(path)}${query ? `?${query}` : ''}`,
    { signal: req.signal },
  );
  if ((res.headers.get('content-type') || '').includes('text/event-stream')) {
    return new Response(res.body, {
      status: res.status,
      headers: {
        'content-type': 'text/event-stream',
        'cache-control': 'no-cache, no-transform',
        connection: 'keep-alive',
        'x-accel-buffering': 'no',
      },
    });
  }
  return NextResponse.json(await res.json().catch(() => ({})), {
    status: res.status,
  });
}
