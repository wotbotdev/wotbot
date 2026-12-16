import { NextRequest, NextResponse } from 'next/server';
import { TENANT_HEADER } from '@/lib/tenant-selection';
import { wotFetch } from '@/lib/wot-api';

async function handle(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  const path = (await context.params).path.join('/');
  if (
    !/^(?:tenants\/[a-z0-9][a-z0-9_-]{0,62}\/admins(?:\/[0-9a-f-]{36})?|platform\/(?:keys(?:\/[0-9a-f-]{36})?|audit-logs))$/.test(
      path,
    )
  ) {
    return NextResponse.json({ detail: 'Unknown resource' }, { status: 404 });
  }
  const { method } = request;
  const result = await wotFetch('/' + path + request.nextUrl.search, {
    method,
    cache: 'no-store',
    headers: { [TENANT_HEADER]: '', 'Content-Type': 'application/json' },
    body: ['POST', 'PATCH'].includes(method) ? await request.text() : undefined,
  });
  return new Response(result.body, {
    status: result.status,
    headers: {
      'Content-Type': 'application/json',
      'Cache-Control': 'no-store',
    },
  });
}
export { handle as GET, handle as POST, handle as PATCH, handle as DELETE };
