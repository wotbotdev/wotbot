// Shared by the sign-in routes (server) and the sign-in page (browser).

/** Why a sign-in did not complete, as `/login?error=` carries it. */
export const SIGN_IN_ERRORS = {
  unavailable: 'Sign-in is unavailable right now. Try again in a moment.',
  denied: 'The sign-in was cancelled at the sign-in provider.',
  rejected:
    'The sign-in provider did not accept the request from WoTBot. Ask an administrator to check how the provider is set up.',
  expired: 'The sign-in took too long or was started elsewhere. Try again.',
  failed: 'The sign-in could not be verified. Try again.',
  'not-allowed':
    'This account has no access to WoTBot, or it was deactivated. Ask an administrator for access.',
} as const;

export type SignInError = keyof typeof SIGN_IN_ERRORS;

/** What an `error` code from the provider (RFC 6749, OpenID Connect) means here. */
export function providerFailure(code: string): SignInError {
  switch (code) {
    case 'access_denied':
    case 'consent_required':
    case 'interaction_required':
    case 'login_required':
      return 'denied';
    case 'server_error':
    case 'temporarily_unavailable':
      return 'unavailable';
    default: // such as invalid_scope or unauthorized_client
      return 'rejected';
  }
}

/** What arrived with a test sign-in, as the backend reports it. */
export interface ReceivedClaims {
  email: string | null;
  email_verified: boolean;
  groups_claim: string;
  groups: string[];
  other_claims: Record<string, string[]>;
  /** Whether the provider can be asked again during a session. */
  checked_in_sessions: boolean;
}

/** The result of a test sign-in as plain text, for the tab it ran in. */
export function describeTestSignIn(received?: ReceivedClaims): string {
  const lines = ['Sign-in test passed. Your WoTBot session has not changed.'];
  if (received) {
    const { email, email_verified, groups, groups_claim } = received;
    lines.push(
      '',
      email
        ? `Email address: ${email} (${email_verified ? 'verified' : 'not verified, so it cannot be used to join'})`
        : 'Email address: none. WoTBot needs one to find or create an account.',
      groups.length > 0
        ? `Groups (claim "${groups_claim}"):\n${groups.map((group) => `  ${group}`).join('\n')}`
        : `Groups: none (nothing in the claim "${groups_claim}")`,
    );
    lines.push(
      received.checked_in_sessions
        ? 'Sessions: checked with the provider every 10 minutes.'
        : 'Sessions: not checked with the provider, because it sent no refresh token. Someone it locks out can keep working until their session expires.',
    );
    const others = Object.entries(received.other_claims);
    if (others.length > 0) {
      lines.push(
        'Other claims:',
        ...others.map(([name, values]) => `  ${name}: ${values.join(', ')}`),
      );
    }
  }
  return [...lines, '', 'You can close this tab.'].join('\n');
}

/** Fired in the browser when the backend no longer accepts the session. */
export const UNAUTHORIZED_EVENT = 'wotbot:unauthorized';

/**
 * Where to start a sign-in that returns to `returnTo` afterwards. With the
 * tenant of a session that just ended, nobody has to enter it again.
 */
export function signInHref(returnTo: string, tenantId?: string | null): string {
  const path = /^\/platform(?:[/?#]|$)/.test(returnTo)
    ? '/platform/login'
    : tenantId
      ? `/t/${encodeURIComponent(tenantId)}/login`
      : '/login';
  return path + `?returnTo=${encodeURIComponent(returnTo)}`;
}
