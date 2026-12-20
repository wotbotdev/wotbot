import assert from 'node:assert/strict';
import test from 'node:test';

import { describeTestSignIn, providerFailure } from './sign-in';

test('only a cancelled sign-in is called cancelled', () => {
  assert.equal(providerFailure('access_denied'), 'denied');
  assert.equal(providerFailure('temporarily_unavailable'), 'unavailable');
  assert.equal(providerFailure('invalid_scope'), 'rejected');
  assert.equal(providerFailure('<script>'), 'rejected');
});

test('a test sign-in shows the groups and claims that arrived', () => {
  const text = describeTestSignIn({
    email: 'vroni@example.org',
    email_verified: false,
    groups_claim: 'groups',
    groups: ['/lakeside', '/region'],
    other_claims: { tenant_id: ['valley'] },
    checked_in_sessions: true,
  });
  assert.match(text, /vroni@example\.org \(not verified/);
  assert.match(text, /claim "groups"\):\n {2}\/lakeside\n {2}\/region\n/);
  assert.match(text, / {2}tenant_id: valley\n/);
  assert.match(text, /Sessions: checked with the provider/);
});

test('a test sign-in says what is missing', () => {
  const text = describeTestSignIn({
    email: null,
    email_verified: false,
    groups_claim: 'groups',
    groups: [],
    other_claims: {},
    checked_in_sessions: false,
  });
  assert.match(text, /Email address: none/);
  assert.match(text, /Groups: none \(nothing in the claim "groups"\)/);
  assert.match(text, /Sessions: not checked/);
  assert.doesNotMatch(text, /Other claims/);
});
