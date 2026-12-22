import assert from 'node:assert/strict';
import test from 'node:test';

import { isInteractionAllowed } from './web-interface-model';

const caps = [
  {
    thingId: 'conveyor',
    affordances: ['speed'],
    ops: ['writeProperty' as const],
  },
  { thingId: 'scanner', affordances: [], ops: ['readProperty' as const] },
];

test('isInteractionAllowed enforces thing, op, and affordance', () => {
  // Allowed: exact thing + op + listed affordance.
  assert.equal(
    isInteractionAllowed(caps, 'writeProperty', 'conveyor', 'speed'),
    true,
  );
  // Empty affordance list means any affordance on that thing.
  assert.equal(
    isInteractionAllowed(caps, 'readProperty', 'scanner', 'anything'),
    true,
  );
});

test('isInteractionAllowed rejects out-of-scope interactions', () => {
  // Wrong affordance on a scoped thing.
  assert.equal(
    isInteractionAllowed(caps, 'writeProperty', 'conveyor', 'direction'),
    false,
  );
  // Op not granted.
  assert.equal(
    isInteractionAllowed(caps, 'invokeAction', 'conveyor', 'speed'),
    false,
  );
  // Thing not in the allowlist.
  assert.equal(
    isInteractionAllowed(caps, 'writeProperty', 'robot-arm', 'speed'),
    false,
  );
});
