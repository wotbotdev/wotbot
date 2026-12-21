import { NextRequest } from 'next/server';

import { relay } from '@/lib/relay';
import { wotFetch } from '@/lib/wot-api';

type RouteContext = { params: Promise<{ groupId: string }> };

export async function PATCH(req: NextRequest, context: RouteContext) {
  const { groupId } = await context.params;
  return relay(
    await wotFetch(`/groups/${encodeURIComponent(groupId)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: await req.text(),
    }),
  );
}

export async function DELETE(_req: NextRequest, context: RouteContext) {
  const { groupId } = await context.params;
  return relay(
    await wotFetch(`/groups/${encodeURIComponent(groupId)}`, {
      method: 'DELETE',
    }),
  );
}
