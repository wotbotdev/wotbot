import { NextRequest } from 'next/server';

import { relay } from '@/lib/relay';
import { wotFetch } from '@/lib/wot-api';

type RouteContext = { params: Promise<{ groupId: string; userId: string }> };

async function change(method: 'PUT' | 'DELETE', context: RouteContext) {
  const { groupId, userId } = await context.params;
  return relay(
    await wotFetch(
      `/groups/${encodeURIComponent(groupId)}/members/${encodeURIComponent(userId)}`,
      { method },
    ),
  );
}

export async function PUT(_req: NextRequest, context: RouteContext) {
  return change('PUT', context);
}

export async function DELETE(_req: NextRequest, context: RouteContext) {
  return change('DELETE', context);
}
