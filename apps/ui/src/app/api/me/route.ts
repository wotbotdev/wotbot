import { NextRequest, NextResponse } from 'next/server';
import { TENANT_COOKIE, TENANT_HEADER } from '@/lib/tenant-selection';

import { getLoginMode, sessionToken } from '@/lib/backend-auth';
import { wotFetch } from '@/lib/wot-api';

/**
 * Who the browser acts as, and whether sign-in is on. 401 means: sign in.
 * 503 means the session cannot be determined.
 */
export async function GET(request: NextRequest) {
  const login = await getLoginMode();
  if (login === null) {
    return NextResponse.json(
      { login, user: null, detail: 'The backend is unavailable' },
      { status: 503 },
    );
  }
  if (login === 'oidc' && !(await sessionToken())) {
    const res = NextResponse.json({ login, user: null }, { status: 401 });
    res.cookies.delete(TENANT_COOKIE);
    return res;
  }
  let res = await wotFetch('/me');
  // A selected tenant may have been suspended or removed in another tab.
  const stale =
    login === 'none' &&
    request.cookies.has(TENANT_COOKIE) &&
    [401, 403, 404].includes(res.status);
  if (stale) res = await wotFetch('/me', { headers: { [TENANT_HEADER]: '' } });
  const body = (await res.json().catch(() => ({}))) as Record<string, unknown>;
  if (!res.ok) {
    return NextResponse.json(
      { login, user: null, detail: body.detail },
      { status: res.status },
    );
  }
  const result = NextResponse.json({ login, user: body });
  if (stale || (login === 'oidc' && request.cookies.has(TENANT_COOKIE)))
    result.cookies.delete(TENANT_COOKIE);
  return result;
}
