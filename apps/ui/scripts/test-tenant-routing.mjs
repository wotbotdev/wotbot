// Run against a disposable UI with alpha.localhost and beta.localhost mapped to alpha and beta.
import assert from 'node:assert/strict';
import { chromium } from 'playwright';

assert.equal(
  process.env.OIDC_TEST_DISPOSABLE,
  '1',
  'Requires a disposable test stack',
);
const central = new URL(process.env.OIDC_TEST_UI ?? 'http://localhost:3000');
const dex = new URL(process.env.OIDC_TEST_DEX ?? 'http://localhost:5556')
  .origin;
for (const url of [central, dex])
  assert(['localhost', '127.0.0.1'].includes(new URL(url).hostname));
const ids = ['alpha', 'beta'];
const origin = (id) => 'http://' + id + '.localhost:' + central.port;
const proxy = origin('proxy');
const allowed = [central.origin, dex, proxy, ...ids.map(origin)];
const browser = await chromium.launch({ channel: process.env.CHROME_CHANNEL });

async function login(page, account) {
  const login = page.locator('input[name=login]');
  await login.waitFor();
  assert.equal(new URL(page.url()).origin, dex);
  await login.fill(account + '@example.org');
  await page.locator('input[name=password]').fill('password');
  await page.locator('button[type=submit]').click();
}

try {
  const context = await browser.newContext();
  context.setDefaultTimeout(30000);
  await context.route('**/*', (route) =>
    allowed.includes(new URL(route.request().url()).origin)
      ? route.continue()
      : route.abort(),
  );
  const admin = await context.newPage();
  await admin.goto(central.origin + '/platform/login');
  await login(admin, 'admin');
  await admin.getByRole('link', { name: 'New tenant' }).waitFor();
  const api = context.request;
  const tenants = central.origin + '/api/admin/tenants';
  const existing = (await (await api.get(tenants)).json()).tenants;
  for (const id of ids) {
    if (!existing.some((row) => row.id === id)) {
      const result = await api.post(tenants, {
        data: {
          id,
          title: id,
          oidc_provider: process.env.OIDC_TEST_PROVIDER ?? 'legacy',
          administrator: { email: 'ada@example.org' },
        },
      });
      assert.equal(result.status(), 201);
    }
    const row = (await (await api.get(tenants + '?id=' + id)).json()).tenant;
    assert.equal(row.login_url, origin(id) + '/');
  }
  const pages = [];
  for (const id of ids) {
    const page = await context.newPage();
    pages.push(page);
    const target = origin(id) + '/settings?tab=users';
    await page.goto(target);
    await login(page, 'ada');
    await page
      .getByRole('row')
      .filter({ hasText: 'ada@example.org' })
      .waitFor();
    assert.equal(page.url(), target);
    assert.equal((await api.get(origin(id) + '/platform/login')).status(), 404);
    assert.equal(
      (await api.get(origin(id) + '/api/admin/tenants')).status(),
      404,
    );
  }
  const me = async (base) =>
    (await (await api.get(base + '/api/me')).json()).user;
  for (const id of ids) assert.equal((await me(origin(id))).tenant_id, id);
  assert.equal((await me(central.origin)).context, 'platform');

  assert.equal((await api.get(origin('unknown') + '/api/me')).status(), 404);
  // A session copied from another host cannot be used even for the same person.
  for (const host of [central.origin, origin('beta')]) {
    const cookie = (await context.cookies(host)).find(
      (item) => item.name === 'wotbot-session',
    );
    assert(cookie);
    const wrong = await api.get(origin('alpha') + '/api/me', {
      headers: { Cookie: cookie.name + '=' + cookie.value },
    });
    assert.equal(wrong.status(), 401);
  }

  const selection = (id) => ({ headers: { 'X-WoTBot-Tenant': id } });
  assert.equal(
    (await api.get(origin('alpha') + '/api/me', selection('beta'))).status(),
    403,
  );
  assert.equal((await api.get(proxy + '/api/me')).status(), 403);
  const embedded = await context.newPage();
  // Include the proxy selection on the OIDC redirect back to this tab.
  await embedded.setExtraHTTPHeaders(selection('alpha').headers);
  await embedded.goto(proxy + '/settings?tab=users');
  await login(embedded, 'ada');
  await embedded
    .getByRole('row')
    .filter({ hasText: 'ada@example.org' })
    .waitFor();
  const bound = await api.get(proxy + '/api/me', selection('alpha'));
  assert.equal((await bound.json()).user.tenant_id, 'alpha');
  assert.equal(
    (await api.get(proxy + '/api/me', selection('beta'))).status(),
    401,
  );

  const logout = await api.post(origin('alpha') + '/api/auth/logout');
  assert(logout.ok());
  await pages[0].goto(
    new URL((await logout.json()).logout_url, origin('alpha')).href,
  );
  await pages[0].getByRole('button', { name: 'Continue' }).waitFor();
  assert.equal(await pages[0].getByLabel('Tenant ID').count(), 0);
  assert.equal(await pages[0].getByText('Platform sign-in').count(), 0);
  assert.equal(await me(origin('alpha')), null);
  assert.equal((await me(origin('beta'))).tenant_id, 'beta');
  await pages[0].goto(origin('alpha') + '/t/beta/login');
  await pages[0].getByRole('alert').first().waitFor();
  assert.equal(new URL(pages[0].url()).origin, origin('alpha'));
  assert.equal(await pages[0].getByLabel('Tenant ID').count(), 0);
  console.log(
    'Concurrent tenant sessions, platform isolation, deep links, sign-in failure and logout passed.',
  );
} finally {
  await browser.close();
}
