import { NextRequest } from 'next/server';

import { wotFetch } from '@/lib/wot-api';

async function relay(res: Response) {
  return new Response(await res.text(), {
    status: res.status,
    headers: {
      'Content-Type': res.headers.get('content-type') || 'application/json',
    },
  });
}

export async function GET() {
  return relay(await wotFetch('/users'));
}

export async function POST(req: NextRequest) {
  return relay(
    await wotFetch('/users', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: await req.text(),
    }),
  );
}
