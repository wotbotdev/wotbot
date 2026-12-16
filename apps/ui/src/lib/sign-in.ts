// Shared by the sign-in routes (server) and the sign-in page (browser).

/** Why a sign-in did not complete, as `/login?error=` carries it. */
export const SIGN_IN_ERRORS = {
  unavailable: 'Sign-in is unavailable right now. Try again in a moment.',
  denied: 'The sign-in was cancelled at the sign-in provider.',
  expired: 'The sign-in took too long or was started elsewhere. Try again.',
  failed: 'The sign-in could not be verified. Try again.',
  'not-allowed':
    'This account has no access to WoTBot, or it was deactivated. Ask an administrator to invite you.',
} as const;

export type SignInError = keyof typeof SIGN_IN_ERRORS;

/** Fired in the browser when the backend no longer accepts the session. */
export const UNAUTHORIZED_EVENT = 'wotbot:unauthorized';

/** Where to start a sign-in that returns to `returnTo` afterwards. */
export function signInHref(returnTo: string): string {
  const path = /^\/platform(?:[/?#]|$)/.test(returnTo)
    ? '/platform/login'
    : '/login';
  return path + `?returnTo=${encodeURIComponent(returnTo)}`;
}
