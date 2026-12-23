import type { ShareLevel } from '@/lib/things-api';

/** Whom a share is for, as one key: a group, a person or everyone. */
export const EVERYONE = 'everyone';

export function shareKey(share: {
  user_id: string | null;
  group_id: string | null;
}): string {
  if (share.group_id !== null) return `g:${share.group_id}`;
  return share.user_id !== null ? `u:${share.user_id}` : EVERYONE;
}

/** The shares to save for these levels, and for whom they include the Things. */
export function panelShares(
  levels: ReadonlyMap<string, ShareLevel>,
  included: ReadonlySet<string>,
) {
  return [...levels].map(([key, level]) => ({
    user_id: key.startsWith('u:') ? key.slice(2) : null,
    group_id: key.startsWith('g:') ? key.slice(2) : null,
    level,
    include_things: included.has(key),
  }));
}
