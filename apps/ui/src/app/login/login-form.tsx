'use client';

import { Suspense } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Bot, CircleAlert } from 'lucide-react';

import { useSession } from '@/components/session-provider';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { getLocalReturnTo } from '@/lib/return-to';
import { Input } from '@/components/ui/input';
import { SIGN_IN_ERRORS, type SignInError } from '@/lib/sign-in';

function isSignInError(value: string | null): value is SignInError {
  return value !== null && Object.hasOwn(SIGN_IN_ERRORS, value);
}

function SignInFailure({ error }: { error: string | null }) {
  if (!isSignInError(error)) return null;
  return (
    <CardContent>
      <Alert variant="destructive">
        <CircleAlert />
        <AlertDescription>{SIGN_IN_ERRORS[error]}</AlertDescription>
      </Alert>
    </CardContent>
  );
}

function SignIn({ fixed }: { fixed: boolean }) {
  const params = useSearchParams();
  const { login, user } = useSession();
  const error = params.get('error');
  const returnTo = getLocalReturnTo(params.get('returnTo') ?? undefined, '/');

  if (login === 'none' || (user && user.auth_type === 'session')) {
    return (
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle>
            {user?.auth_type === 'session'
              ? `Signed in as ${user.preferred_username ?? user.email}`
              : 'No sign-in needed'}
          </CardTitle>
          <CardDescription>
            {login === 'none'
              ? 'This WoTBot does not require signing in.'
              : 'You are already signed in.'}
          </CardDescription>
        </CardHeader>
        {/* A test sign-in fails while one stays signed in. */}
        {login !== 'none' && <SignInFailure error={error} />}
        <CardFooter>
          <Button asChild className="w-full">
            <Link href={returnTo}>Continue</Link>
          </Button>
        </CardFooter>
      </Card>
    );
  }

  return (
    <Card className="w-full max-w-sm">
      <CardHeader>
        <CardTitle>Sign in to WoTBot</CardTitle>
        <CardDescription>
          {isSignInError(error)
            ? 'The last sign-in did not complete.'
            : fixed
              ? 'Continue with your organization.'
              : 'Enter your tenant ID to continue with your organization.'}
        </CardDescription>
      </CardHeader>
      <SignInFailure error={error} />
      <CardFooter className="flex-col gap-4">
        <form
          action="/api/auth/login"
          method="get"
          className="w-full space-y-4"
        >
          {!fixed && (
            <label className="block space-y-1.5 text-sm font-medium">
              Tenant ID
              <Input
                required
                name="tenant"
                autoCapitalize="none"
                spellCheck={false}
                maxLength={63}
                placeholder="example-team"
                pattern="[a-z0-9][a-z0-9_\-]{0,62}"
              />
            </label>
          )}
          <input type="hidden" name="returnTo" value={returnTo} />
          <Button type="submit" className="w-full">
            Continue
          </Button>
        </form>
        {!fixed && (
          <a
            className="text-sm text-muted-foreground hover:underline"
            href="/platform/login"
          >
            Platform sign-in
          </a>
        )}
      </CardFooter>
    </Card>
  );
}

export function LoginForm({ fixed }: { fixed: boolean }) {
  return (
    <main className="flex h-full flex-col items-center justify-center gap-6 p-6">
      <div className="flex items-center gap-2 text-lg font-semibold">
        <Bot className="size-6" />
        WoTBot
      </div>
      <Suspense fallback={null}>
        <SignIn fixed={fixed} />
      </Suspense>
    </main>
  );
}
