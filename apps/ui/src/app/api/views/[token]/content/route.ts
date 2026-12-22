import { NextRequest } from 'next/server';

import { fetchWithView } from '@/lib/views';

type RouteContext = { params: Promise<{ token: string }> };

// The picture of an image view, for the view page's <img>.
export async function GET(_req: NextRequest, context: RouteContext) {
  const { token } = await context.params;
  const res = await fetchWithView(token, '/api/views/content');
  if (!res.ok || !res.body) {
    return new Response('Picture not found', { status: res.status });
  }
  const headers = new Headers({
    'content-type':
      res.headers.get('content-type') || 'application/octet-stream',
    'cache-control': 'private, no-store',
    'x-content-type-options': 'nosniff',
    'content-security-policy': "sandbox; default-src 'none'",
    'referrer-policy': 'no-referrer',
  });
  const length = res.headers.get('content-length');
  if (length) headers.set('content-length', length);
  return new Response(res.body, { headers });
}
