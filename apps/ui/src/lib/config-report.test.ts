import assert from 'node:assert/strict';
import test from 'node:test';

import { formatConfigValue, type ConfigField } from './config-report';

function field(
  overrides: Partial<ConfigField> & { name: string },
): ConfigField {
  return {
    value: null,
    configured: false,
    is_default: false,
    secret: false,
    note: null,
    ...overrides,
  };
}

test('formatConfigValue renders empty and false values distinctly', () => {
  assert.equal(formatConfigValue(field({ name: 'A', value: '' })), 'not set');
  assert.equal(formatConfigValue(field({ name: 'B', value: null })), 'not set');
  assert.equal(formatConfigValue(field({ name: 'C', value: false })), 'false');
  assert.equal(formatConfigValue(field({ name: 'D', value: 0 })), '0');
  assert.equal(
    formatConfigValue(
      field({ name: 'E', value: '•••••••• (set)', secret: true }),
    ),
    '•••••••• (set)',
  );
});
