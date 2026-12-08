import { NextResponse } from 'next/server';

import { SESSION_COOKIE, sessionToken } from '@/lib/backend-auth';
import { getWotbotUrl } from '@/lib/backend-env';
import { TENANT_COOKIE } from '@/lib/tenant-selection';

/**
 * Ends the browser's session. Answers with the sign-in provider's logout URL
 * (if it has one), where the browser goes next to end that session as well.
 */
export async function POST() {
  const token = await sessionToken();
  let logoutUrl: string | null = null;
  if (token) {
    try {
      const res = await fetch(`${getWotbotUrl()}/api/auth/logout`, {
        method: 'POST',
        cache: 'no-store',
        headers: { Authorization: `Bearer ${token}` },
      });
      const body = (await res.json().catch(() => ({}))) as {
        logout_url?: unknown;
      };
      logoutUrl = typeof body.logout_url === 'string' ? body.logout_url : null;
    } catch {
      // The cookie goes either way; the session then simply expires.
    }
  }
  const response = NextResponse.json({ logout_url: logoutUrl });
  response.cookies.delete(SESSION_COOKIE);
  response.cookies.delete(TENANT_COOKIE);
  return response;
}
