/** API keys and jobs of an account that joined by signing in can pause. */
export interface Pausing {
  /** They wait for the owner's next sign-in. */
  is_paused: boolean;
  /** When they pause unless the owner signs in; null if that does not apply. */
  pauses_at: string | null;
}

const WARN_DAYS = 7;

/** What to tell an admin about it; null if there is nothing to say yet. */
export function pauseNotice(
  { is_paused, pauses_at }: Pausing,
  now = Date.now(),
): string | null {
  if (is_paused) return 'paused until the next sign-in';
  if (!pauses_at) return null;
  const at = new Date(pauses_at).getTime();
  if (at - now > WARN_DAYS * 24 * 60 * 60 * 1000) return null;
  const day = new Date(at).toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
  });
  return `will pause on ${day} without a sign-in`;
}
