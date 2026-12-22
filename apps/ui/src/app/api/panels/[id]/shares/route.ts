import { NextRequest, NextResponse } from 'next/server';

import { wotFetch } from '@/lib/wot-api';

type RouteContext = { params: Promise<{ id: string }> };

function sharesPath(id: string): string {
  return `/panels/${encodeURIComponent(id)}/shares`;
}

export async function GET(_req: NextRequest, context: RouteContext) {
  const { id } = await context.params;
  const res = await wotFetch(sharesPath(id));
  return NextResponse.json(await res.json(), { status: res.status });
}

export async function PUT(req: NextRequest, context: RouteContext) {
  const { id } = await context.params;
  const res = await wotFetch(sharesPath(id), {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: await req.text(),
  });
  return NextResponse.json(await res.json(), { status: res.status });
}
