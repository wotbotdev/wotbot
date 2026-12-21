import { NextResponse } from 'next/server';

import { jobRunnerFetch } from '@/lib/job-runner-api';

export const runtime = 'nodejs';
export const dynamic = 'force-dynamic';

export async function GET(request: Request) {
  // Sent by the browser when it reconnects: go on after what it has seen.
  const lastEventId = request.headers.get('last-event-id');
  const res = await jobRunnerFetch('/jobs/events', {
    headers: {
      Accept: 'text/event-stream',
      ...(lastEventId ? { 'Last-Event-ID': lastEventId } : {}),
    },
    cache: 'no-store',
  });

  if (!res.ok) {
    if (res.status === 404 || res.status === 501) {
      return new Response(null, {
        status: 204,
        headers: {
          'Cache-Control': 'no-store',
          'X-Jobs-Events-Unavailable': '1',
        },
      });
    }

    const body = await res.json().catch(() => ({}));
    return NextResponse.json(body, { status: res.status });
  }

  if (!res.body) {
    return NextResponse.json(
      { detail: 'Upstream stream unavailable' },
      { status: 502 },
    );
  }

  return new Response(res.body, {
    status: res.status,
    headers: {
      'Content-Type': 'text/event-stream',
      'Cache-Control': 'no-cache, no-transform',
      Connection: 'keep-alive',
    },
  });
}
