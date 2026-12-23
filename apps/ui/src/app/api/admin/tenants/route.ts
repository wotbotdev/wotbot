import { NextRequest, NextResponse } from 'next/server';
import { TENANT_HEADER, TENANT_COOKIE } from '@/lib/tenant-selection';
import { wotFetch } from '@/lib/wot-api';

// Platform management is independent of any development workspace.
async function handle(request: NextRequest) {
  const { method } = request;
  const id = request.nextUrl.searchParams.get('id');
  const headers = { [TENANT_HEADER]: '', 'Content-Type': 'application/json' };
  if (
    (id !== null || !['GET', 'POST'].includes(method)) &&
    (!id || !/^[a-z0-9][a-z0-9_-]{0,62}$/.test(id))
  ) {
    return NextResponse.json({ detail: 'Invalid tenant ID' }, { status: 400 });
  }
  if (method === 'GET') {
    const [tenants, profiles, features] = await Promise.all(
      [
        id ? '/tenants/' + id : '/tenants',
        '/inference-profiles',
        '/deployment-features',
      ].map((path) => wotFetch(path, { headers, cache: 'no-store' })),
    );
    if (!tenants.ok) return tenants;
    if (!profiles.ok) return profiles;
    if (!features.ok) return features;
    return NextResponse.json({
      ...(id
        ? { tenant: await tenants.json() }
        : { tenants: (await tenants.json()).items }),
      profiles: (await profiles.json()).items,
      unavailable: (await features.json()).unavailable,
    });
  }
  const response = await wotFetch(
    method === 'POST' ? '/tenants' : '/tenants/' + id,
    {
      method,
      headers,
      body: method === 'DELETE' ? undefined : await request.text(),
    },
  );
  const result =
    response.status === 204
      ? null
      : await response
          .json()
          .catch(() => ({ detail: 'Invalid server response' }));
  const reply =
    result === null
      ? new NextResponse(null, { status: response.status })
      : NextResponse.json(result, { status: response.status });
  if (
    response.ok &&
    id &&
    request.cookies.get(TENANT_COOKIE)?.value === id &&
    (method === 'DELETE' || result?.status === 'suspended')
  ) {
    reply.cookies.delete(TENANT_COOKIE);
  }
  return reply;
}

export { handle as GET, handle as POST, handle as PATCH, handle as DELETE };
