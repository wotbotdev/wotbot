import { cookies } from 'next/headers';
import { NextRequest, NextResponse } from 'next/server';

import { wotFetch } from '@/lib/wot-api';
import {
  DEFAULT_TENANT_ID,
  TENANT_COOKIE,
  TENANT_HEADER,
} from '@/lib/tenant-selection';

interface TenantItem {
  id: string;
  title: string;
}

// Lists tenants and the one this browser works in. `enabled` is false when
// the backend runs without tenants (the route is not mounted there).
export async function GET() {
  const current =
    (await cookies()).get(TENANT_COOKIE)?.value || DEFAULT_TENANT_ID;
  // List without a selected tenant, so a stale cookie cannot hide the list.
  const res = await wotFetch('/tenants', {
    headers: { [TENANT_HEADER]: '' },
  });
  if (res.status === 404) {
    return NextResponse.json({ enabled: false, current, items: [] });
  }
  const body = await res.json();
  if (!res.ok) {
    return NextResponse.json(body, { status: res.status });
  }
  const items = ((body as { items?: TenantItem[] }).items ?? []).map(
    ({ id, title }) => ({ id, title }),
  );
  return NextResponse.json({ enabled: true, current, items });
}

// Selects the tenant for this browser; later requests forward it.
export async function POST(req: NextRequest) {
  const { id } = (await req.json().catch(() => ({}))) as { id?: unknown };
  if (typeof id !== 'string' || !id.trim()) {
    return NextResponse.json(
      { detail: 'Tenant id is required' },
      { status: 400 },
    );
  }
  const store = await cookies();
  if (id === DEFAULT_TENANT_ID) {
    store.delete(TENANT_COOKIE);
  } else {
    store.set(TENANT_COOKIE, id.trim(), {
      path: '/',
      sameSite: 'lax',
      httpOnly: true,
      maxAge: 60 * 60 * 24 * 365,
    });
  }
  return NextResponse.json({ current: id });
}
