import { NextRequest } from 'next/server';

import { wotFetch } from '@/lib/wot-api';

type RouteContext = { params: Promise<{ userId: string }> };

async function relay(res: Response) {
  if (res.status === 204) {
    return new Response(null, { status: 204 });
  }
  return new Response(await res.text(), {
    status: res.status,
    headers: {
      'Content-Type': res.headers.get('content-type') || 'application/json',
    },
  });
}

export async function PATCH(req: NextRequest, context: RouteContext) {
  const { userId } = await context.params;
  return relay(
    await wotFetch(`/users/${encodeURIComponent(userId)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: await req.text(),
    }),
  );
}

export async function DELETE(_req: NextRequest, context: RouteContext) {
  const { userId } = await context.params;
  return relay(
    await wotFetch(`/users/${encodeURIComponent(userId)}`, {
      method: 'DELETE',
    }),
  );
}
