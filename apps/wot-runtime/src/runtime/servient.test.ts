import assert from 'node:assert/strict';
import test from 'node:test';

import { createServient, supportedProtocols } from './servient.js';

/**
 * Things are written by the admins of every tenant. A "file" form would read and
 * write the files of this process, whose environment holds the token for the
 * credentials of all of them.
 */
test('a Thing cannot reach the files of the runtime', () => {
  const servient = createServient();

  assert.equal(servient.hasClientFor('file'), false);
  assert.throws(() => servient.getClientFor('file'));
});

test('the protocols it reports are those it can speak', () => {
  const servient = createServient();

  assert.deepEqual([...servient.getClientSchemes()].sort(), [...supportedProtocols].sort());
});
