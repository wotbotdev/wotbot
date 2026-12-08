import { NextResponse } from 'next/server';

import { getLoginMode, sessionToken } from '@/lib/backend-auth';
import { wotFetch } from '@/lib/wot-api';

/**
 * Who the browser acts as, and whether sign-in is on. 401 means: sign in.
 * 503 means the backend cannot tell; the app then loads and shows its errors.
 */
export async function GET() {
  const login = await getLoginMode();
  if (login === null) {
    return NextResponse.json(
      { login, user: null, detail: 'The backend is unavailable' },
      { status: 503 },
    );
  }
  if (login === 'oidc' && !(await sessionToken())) {
    return NextResponse.json({ login, user: null }, { status: 401 });
  }
  const res = await wotFetch('/me');
  const body = (await res.json().catch(() => ({}))) as Record<string, unknown>;
  if (!res.ok) {
    return NextResponse.json(
      { login, user: null, detail: body.detail },
      { status: res.status },
    );
  }
  return NextResponse.json({ login, user: body });
}
