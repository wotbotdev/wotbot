import { NextRequest, NextResponse } from 'next/server';
import { getLoginMode, secureCookies } from '@/lib/backend-auth';
import { TENANT_COOKIE } from '@/lib/tenant-selection';
import { fetchWotbot } from '@/lib/wotbot-backend';

async function select(req: NextRequest) {
  if ((await getLoginMode()) !== 'none') {
    return NextResponse.json(
      { detail: 'Development access is disabled' },
      { status: 403 },
    );
  }
  const enter = req.method === 'POST';
  const id = enter
    ? (await req.json().catch(() => null))?.id
    : req.cookies.get(TENANT_COOKIE)?.value;
  if (typeof id !== 'string' || !/^[a-z0-9][a-z0-9_-]{0,62}$/.test(id)) {
    return NextResponse.json({ detail: 'Invalid tenant ID' }, { status: 400 });
  }
  const res = await fetchWotbot(
    '/api/development/' + (enter ? 'enter' : 'leave'),
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tenant_id: id }),
    },
    { asServer: true },
  );
  if (!res.ok) return res;
  const response = NextResponse.json({ current: enter ? id : null });
  if (enter)
    response.cookies.set(TENANT_COOKIE, id, {
      httpOnly: true,
      secure: secureCookies(req.headers),
      path: '/',
      sameSite: 'lax',
    });
  else response.cookies.delete(TENANT_COOKIE);
  return response;
}
export { select as POST, select as DELETE };
