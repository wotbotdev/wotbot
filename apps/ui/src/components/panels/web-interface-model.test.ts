import assert from 'node:assert/strict';
import test from 'node:test';

import { parsePanelValidation } from './panel-validation-model';
import { isInteractionAllowed } from './web-interface-model';

const caps = [
  {
    thingId: 'conveyor',
    affordances: ['speed'],
    ops: ['writeProperty' as const],
  },
  { thingId: 'scanner', affordances: [], ops: ['readProperty' as const] },
];

test('validation evidence is parsed for both successful and failed panel edits', () => {
  const validation = {
    status: 'passed',
    report_id: 'a'.repeat(32),
    previous_reports: ['b'.repeat(32)],
    attempt: 2,
    repairs_remaining: 1,
    retry_allowed: false,
    has_screenshot: true,
    has_narrow_screenshot: true,
    visual_review: {
      status: 'warnings',
      mode: 'advisory',
      latency_ms: 1234,
      assessments: [
        {
          viewport: 'normal',
          category: 'overlap',
          verdict: 'absent',
          evidence: '',
        },
        {
          viewport: 'narrow',
          category: 'clipped_text',
          verdict: 'present',
          evidence: 'Legend is clipped at the right edge.',
        },
      ],
    },
    checks: { checks: [{ label: 'map rendered', passed: true, error: null }] },
    diagnostics: [],
    untested_operations: ['user_interactions'],
  };
  const parsed = parsePanelValidation(validation);
  assert.equal(parsed?.reportId, 'a'.repeat(32));
  assert.equal(parsed?.attempt, 2);
  assert.deepEqual(parsed?.previousReports, ['b'.repeat(32)]);
  assert.equal(parsed?.hasScreenshot, true);
  assert.equal(parsed?.hasNarrowScreenshot, true);
  assert.equal(parsed?.status, 'passed');
  assert.equal(parsed?.visualReview?.status, 'warnings');
  assert.equal(parsed?.visualReview?.findings.length, 1);
  assert.equal(parsed?.visualReview?.findings[0].viewport, 'narrow');
  const failed = parsePanelValidation({ ...validation, status: 'failed' });
  assert.equal(failed?.status, 'failed');
});

test('validation rejects untrusted report paths and malformed check payloads', () => {
  const parsed = parsePanelValidation({
    status: 'failed',
    report_id: '../secrets',
    previous_reports: ['https://example.com', 'c'.repeat(32)],
    checks: { checks: [null, { label: 'not boolean', passed: 'true' }, {}] },
    diagnostics: [
      null,
      { message: 99 },
      { kind: 'self_check', message: 'Failed' },
    ],
  });
  assert.equal(parsed?.reportId, undefined);
  assert.deepEqual(parsed?.previousReports, ['c'.repeat(32)]);
  assert.equal(parsed?.checks.length, 1);
  assert.equal(parsed?.checks[0].passed, false);
  assert.equal(parsed?.diagnostics.length, 1);
});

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
