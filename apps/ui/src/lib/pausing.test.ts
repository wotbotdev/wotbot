import assert from 'node:assert/strict';
import test from 'node:test';

import { pauseNotice } from './pausing';

const NOW = Date.parse('2026-12-20T12:00:00Z');
const inDays = (days: number) =>
  new Date(NOW + days * 24 * 60 * 60 * 1000).toISOString();

test('admins are told a week before keys and jobs pause', () => {
  const notice = (is_paused: boolean, pauses_at: string | null) =>
    pauseNotice({ is_paused, pauses_at }, NOW);
  assert.equal(notice(false, null), null);
  assert.equal(notice(false, inDays(8)), null);
  assert.match(
    notice(false, inDays(6)) ?? '',
    /^will pause on .+ without a sign-in$/,
  );
  assert.equal(notice(true, inDays(-1)), 'paused until the next sign-in');
  // Paused at once, because the sign-in provider no longer lets them in.
  assert.equal(notice(true, null), 'paused until the next sign-in');
});
