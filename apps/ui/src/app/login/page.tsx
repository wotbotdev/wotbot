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
import { SIGN_IN_ERRORS, signInHref, type SignInError } from '@/lib/sign-in';

function isSignInError(value: string | null): value is SignInError {
  return value !== null && Object.hasOwn(SIGN_IN_ERRORS, value);
}

function SignIn() {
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
            : 'You are signed out.'}
        </CardDescription>
      </CardHeader>
      {isSignInError(error) && (
        <CardContent>
          <Alert variant="destructive">
            <CircleAlert />
            <AlertDescription>{SIGN_IN_ERRORS[error]}</AlertDescription>
          </Alert>
        </CardContent>
      )}
      <CardFooter>
        <Button asChild className="w-full">
          {/* A plain link: the sign-in leaves the app for the provider. */}
          <a href={signInHref(returnTo)}>Sign in</a>
        </Button>
      </CardFooter>
    </Card>
  );
}

export default function LoginPage() {
  return (
    <main className="flex h-full flex-col items-center justify-center gap-6 p-6">
      <div className="flex items-center gap-2 text-lg font-semibold">
        <Bot className="size-6" />
        WoTBot
      </div>
      <Suspense fallback={null}>
        <SignIn />
      </Suspense>
    </main>
  );
}
