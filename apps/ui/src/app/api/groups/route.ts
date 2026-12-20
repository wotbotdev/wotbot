import { NextRequest } from 'next/server';

import { relay } from '@/lib/relay';
import { wotFetch } from '@/lib/wot-api';

export async function GET() {
  return relay(await wotFetch('/groups'));
}

export async function POST(req: NextRequest) {
  return relay(
    await wotFetch('/groups', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: await req.text(),
    }),
  );
}
