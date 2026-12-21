import { NextResponse } from 'next/server';

import type { SignInError } from '@/lib/sign-in';

/**
 * A redirect with a relative `Location`. The request URL cannot be trusted to
 * name the public host behind a reverse proxy; the browser resolves a relative
 * location against the address it actually used.
 */
export function redirectTo(location: string): NextResponse {
  return new NextResponse(null, {
    status: 303,
    headers: { Location: location, 'Cache-Control': 'no-store' },
  });
}

export function signInFailed(reason: SignInError): NextResponse {
  return redirectTo(`/login?error=${reason}`);
}
