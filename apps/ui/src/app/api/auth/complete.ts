import { timingSafeEqual } from 'node:crypto';

import { NextRequest, NextResponse } from 'next/server';

import { redirectTo, signInFailed } from '@/app/api/auth/redirect';
import {
  loginStateCookie,
  quietSignInCookie,
  sessionCookie,
} from '@/lib/backend-auth';
import { isEmbedPath, quietSignInFailed } from '@/lib/embed';
import { getLocalReturnTo } from '@/lib/return-to';
import {
  describeTestSignIn,
  providerFailure,
  type ReceivedClaims,
  type SignInError,
} from '@/lib/sign-in';
import { TENANT_COOKIE } from '@/lib/tenant-selection';
import { fetchWotbot } from '@/lib/wotbot-backend';

function sameState(expected: string | undefined, actual: string | null) {
  if (!expected || !actual) {
    return false;
  }
  const a = Buffer.from(expected);
  const b = Buffer.from(actual);
  return a.length === b.length && timingSafeEqual(a, b);
}

function failureFor(status: number): SignInError {
  switch (status) {
    case 400:
      return 'expired';
    case 401:
      return 'failed';
    case 403:
      return 'not-allowed';
    default:
      return 'unavailable';
  }
}

/** The sign-in provider sends the browser back here with `code` and `state`. */
export async function completeSignIn(req: NextRequest, providerId: string) {
  const params = req.nextUrl.searchParams;
  const state = params.get('state');
  const code = params.get('code');
  const loginState = loginStateCookie(req.headers);
  const expected = req.cookies.get(loginState.name)?.value;

  const quietCookie = quietSignInCookie(req.headers);
  const quietReturnTo = req.cookies.get(quietCookie.name)?.value;
  // A frame has nowhere to show the sign-in page, so it gets its own page back.
  const framed = quietReturnTo && getLocalReturnTo(quietReturnTo, '');
  const failed = (reason: SignInError) =>
    framed && isEmbedPath(framed)
      ? redirectTo(quietSignInFailed(framed))
      : signInFailed(reason);

  const finish = (response: ReturnType<typeof redirectTo>) => {
    response.cookies.delete(loginState);
    if (quietReturnTo !== undefined) response.cookies.delete(quietCookie);
    return response;
  };

  const error = params.get('error');
  if (error) {
    // Anyone can open this address with any text, so it goes to the log only.
    const reason = JSON.stringify(
      [error, params.get('error_description') ?? ''].map((text) =>
        text.slice(0, 200),
      ),
    );
    console.warn(`Sign-in provider ${providerId} returned an error: ${reason}`);
    return finish(failed(providerFailure(error)));
  }
  if (!code || !sameState(expected, state)) {
    return finish(failed('expired'));
  }

  const res = await fetchWotbot(
    '/api/auth/callback',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        code,
        state,
        provider_id: providerId,
        issuer: params.get('iss'),
      }),
    },
    { asServer: true },
  );
  const body = (await res.json().catch(() => ({}))) as {
    probe?: boolean;
    received?: ReceivedClaims;
    session_token?: unknown;
    expires_at?: unknown;
    return_to?: unknown;
  };
  if (res.ok && body.probe === true) {
    const response = new NextResponse(describeTestSignIn(body.received), {
      headers: {
        'Content-Type': 'text/plain; charset=utf-8',
        'X-Content-Type-Options': 'nosniff',
        'Cache-Control': 'no-store',
      },
    });
    return finish(response);
  }
  if (!res.ok || typeof body.session_token !== 'string') {
    return finish(failed(res.ok ? 'unavailable' : failureFor(res.status)));
  }

  const returnTo = getLocalReturnTo(
    typeof body.return_to === 'string' ? body.return_to : undefined,
    '/',
  );
  const expires =
    typeof body.expires_at === 'string' ? new Date(body.expires_at) : undefined;
  const response = finish(redirectTo(returnTo));
  response.cookies.set({
    ...sessionCookie(req.headers),
    value: body.session_token,
    ...(expires && !Number.isNaN(expires.getTime()) ? { expires } : {}),
  });
  // A tenant picked before signing in belongs to whoever used the browser
  // then; signed-in users start in their own tenant.
  response.cookies.delete(TENANT_COOKIE);
  return response;
}
