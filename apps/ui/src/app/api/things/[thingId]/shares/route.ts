import { NextRequest, NextResponse } from 'next/server';
import { wotFetch } from '@/lib/wot-api';

type RouteContext = { params: Promise<{ thingId: string }> };

function sharesPath(thingId: string): string {
  return `/things/${encodeURIComponent(thingId)}/shares`;
}

export async function GET(_req: NextRequest, context: RouteContext) {
  const { thingId } = await context.params;
  const res = await wotFetch(sharesPath(thingId));
  return NextResponse.json(await res.json(), { status: res.status });
}

export async function PUT(req: NextRequest, context: RouteContext) {
  const { thingId } = await context.params;
  const res = await wotFetch(sharesPath(thingId), {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: await req.text(),
  });
  return NextResponse.json(await res.json(), { status: res.status });
}
