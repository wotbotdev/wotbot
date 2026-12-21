// Run only on a disposable, loopback-only deployment with the demo Dex accounts.
import assert from 'node:assert/strict';
import { chromium } from 'playwright';
const origin = new URL(process.env.OIDC_TEST_UI ?? 'http://localhost:3000')
  .origin;
const dex = new URL(process.env.OIDC_TEST_DEX ?? 'http://localhost:5556')
  .origin;
for (const url of [origin, dex])
  assert(['localhost', '127.0.0.1'].includes(new URL(url).hostname));
assert.equal(
  process.env.OIDC_TEST_DISPOSABLE,
  '1',
  'Requires a disposable test stack',
);
const provider = process.env.OIDC_TEST_PROVIDER ?? 'legacy';
const browser = await chromium.launch({ channel: process.env.CHROME_CHANNEL });
const id = 'oidc-' + Date.now();
const open = async (path) => {
  const page = await browser.newPage();
  page.setDefaultTimeout(20000);
  await page
    .context()
    .route('**/*', (route) =>
      [origin, dex].includes(new URL(route.request().url()).origin)
        ? route.continue()
        : route.abort(),
    );
  await page.goto(origin + path, { timeout: 60000 });
  return page;
};
const button = (page, name) => page.getByRole('button', { name, exact: true });
async function login(page, account) {
  const login = page.locator('input[name=login]');
  await login.waitFor();
  assert.equal(new URL(page.url()).origin, dex);
  await login.fill(account + '@example.org');
  await page.locator('input[name=password]').fill('password');
  await page.locator('button[type=submit]').click();
}
try {
  const page = await open('/');
  await page.getByLabel('Tenant ID').waitFor();
  assert.equal(await page.locator('a[href="/platform/login"]').count(), 0);
  await page.goto(origin + '/platform/login');
  await login(page, 'admin');
  await page.getByRole('link', { name: 'New tenant' }).click();
  await page.locator('input[name=id]').fill(id);
  await page.locator('input[name=title]').fill(id);
  await page.locator('input[name=admin]').fill('ada@example.org');
  await page.locator('select[name=oidc_provider]').selectOption(provider);
  await button(page, 'Create tenant').click();
  await page.getByRole('link', { name: id, exact: true }).click();
  await page.getByRole('tab', { name: 'Authentication' }).click();
  await button(page, 'Test connection').click();
  await page.getByText('Discovery and signing keys verified').waitFor();
  await page.setViewportSize({ width: 390, height: 844 });
  assert(
    await page
      .locator('main>div.overflow-auto')
      .evaluate((el) => el.scrollWidth === el.clientWidth),
  );
  const pending = page.context().waitForEvent('page');
  await button(page, 'Test sign-in').click();
  const probe = await pending;
  await login(probe, 'mia');
  await probe.getByText(/Sign-in test passed/).waitFor();
  assert.equal(
    (await (await page.request.get(origin + '/api/me')).json()).user.context,
    'platform',
  );
  await probe.close();
  const tenant = await open('/settings?tab=users');
  await tenant.getByLabel('Tenant ID').fill(id);
  await button(tenant, 'Continue').click();
  await login(tenant, 'ada');
  await tenant
    .getByRole('row')
    .filter({ hasText: 'ada@example.org' })
    .waitFor();
  assert.equal(new URL(tenant.url()).pathname, '/settings');
  assert.equal(
    (await (await tenant.request.get(origin + '/api/me')).json()).user
      .tenant_id,
    id,
  );
  assert.equal(
    (
      await tenant.request.get(origin + '/api/admin/platform/auth-providers')
    ).status(),
    403,
  );
  const logout = await tenant.request.post(origin + '/api/auth/logout');
  assert(logout.ok());
  assert.equal((await tenant.request.get(origin + '/api/me')).status(), 401);
  const direct = await open(
    '/t/' + id + '/login?returnTo=%2Fsettings%3Ftab%3Dusers',
  );
  await login(direct, 'ada');
  await direct
    .getByRole('row')
    .filter({ hasText: 'ada@example.org' })
    .waitFor();
  await page.getByRole('tab', { name: 'Administrators' }).click();
  await button(page, 'Reset identity').click();
  await button(page.getByRole('dialog'), 'Reset identity').click();
  await page.getByText(/Invited$/).waitFor();
  assert.equal((await direct.request.get(origin + '/api/me')).status(), 401);
  console.log(
    'Platform, provider checks, mobile layout, tenant sign-in, deep links, logout and identity reset passed.',
  );
} finally {
  await browser.close();
}
