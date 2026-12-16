import assert from 'node:assert/strict';
import test from 'node:test';
import { signInHref } from './sign-in';
import { sessionRedirect, tenantHeaderFor } from './tenant-selection';

test('workspace selection requires development mode and an explicit tenant', () => {
  for (const id of ['default', 'tenant-2']) {
    assert.deepEqual(tenantHeaderFor(id, 'none'), { 'X-WoTBot-Tenant': id });
    assert.deepEqual(tenantHeaderFor(id, 'oidc'), {});
    assert.deepEqual(tenantHeaderFor(id, null), {});
  }
  for (const invalid of [null, undefined, '', '../a', 'A', 'a'.repeat(64)])
    assert.deepEqual(tenantHeaderFor(invalid, 'none'), {});
});
test('workspace deep links never mount for the platform', () => {
  for (const path of ['/', '/chat/abc', '/settings', '/embed/chat', '/jobs']) {
    assert.equal(sessionRedirect(path, 'platform'), '/platform');
    assert.equal(sessionRedirect(path, 'tenant'), null);
  }
  for (const path of [
    '/platform',
    '/platform/tenants/create',
    '/platform/tenants/team-a/edit',
  ]) {
    assert.equal(sessionRedirect(path, 'tenant'), '/');
    assert.equal(sessionRedirect(path, 'platform'), null);
  }
  assert.equal(sessionRedirect('/platform-extra', 'platform'), '/platform');
  assert.equal(sessionRedirect('/login', 'platform'), null);
  assert.equal(sessionRedirect('/platform', undefined), null);
});

test('expired sessions retain deep links and select the correct sign-in page', () => {
  for (const [path, login] of [
    ['/settings?tab=users', '/login'],
    ['/platform/tenants/acme/edit?tab=authentication', '/platform/login'],
    ['/platform-extra', '/login'],
  ]) {
    const next = new URL(signInHref(path), 'https://app.example.org');
    assert.equal(next.pathname, login);
    assert.equal(next.searchParams.get('returnTo'), path);
  }
});
