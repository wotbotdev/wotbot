import assert from 'node:assert/strict';
import test from 'node:test';
import { resolveRoute, restrictedPath } from './tenant-routing';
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
  for (const path of ['/', '/things/abc', '/settings', '/jobs']) {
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
  assert.equal(
    signInHref('/jobs?tab=all', 'alpha'),
    '/t/alpha/login?returnTo=%2Fjobs%3Ftab%3Dall',
  );
  assert.equal(
    signInHref('/platform', 'alpha'),
    '/platform/login?returnTo=%2Fplatform',
  );
});

test('tenant routing restricts headers to configured hosts', () => {
  const routes = {
    central: 'https://app.example.org',
    domains: { 'https://a.example.org': 'alpha' },
    proxy_domains: ['https://proxy.example.org'],
  };
  const lookup = (host: string, value?: string) => {
    const headers = new Headers({
      host,
      'X-Forwarded-Host': 'app.example.org',
      'X-WoTBot-UI-Tenant': 'override',
    });
    if (value !== undefined) headers.set('X-WoTBot-Tenant', value);
    return resolveRoute(routes, headers);
  };
  assert.deepEqual(lookup('app.example.org'), {
    origin: routes.central,
    tenant: null,
  });
  assert.equal(lookup('app.example.org', 'alpha'), 403);
  const fixed = { origin: 'https://a.example.org', tenant: 'alpha' };
  assert.deepEqual(lookup('A.EXAMPLE.ORG:443'), fixed);
  assert.deepEqual(lookup('a.example.org', 'alpha'), fixed);
  assert.equal(lookup('a.example.org', 'beta'), 403);
  assert.equal(lookup('a.example.org:3000'), 404);
  assert.equal(lookup('unknown.example.org', 'alpha'), 404);
  for (const invalid of [undefined, '', 'a,b', '../alpha', 'A'])
    assert.equal(lookup('proxy.example.org', invalid), 403);
  assert.deepEqual(lookup('proxy.example.org', 'beta'), {
    origin: 'https://proxy.example.org',
    tenant: 'beta',
  });
});

test('customer hosts cannot serve platform pages or APIs', () => {
  for (const path of [
    '/platform',
    '/platform/login',
    '/api/admin/tenants',
    '/api/config',
    '/api/tenants',
  ])
    assert(restrictedPath(path));
  for (const path of [
    '/api/me',
    '/settings',
    '/api/users',
    '/api/auth/callback/company',
    '/platform-extra',
  ])
    assert(!restrictedPath(path));
});
