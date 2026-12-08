// Shared by the browser (tenant switcher) and the server (backend proxies).
// The selected tenant lives in a cookie; server routes forward it to the
// backend as a header. No cookie means the default tenant.

export const TENANT_COOKIE = 'wotbot-tenant';
export const TENANT_HEADER = 'X-WoTBot-Tenant';
export const DEFAULT_TENANT_ID = 'default';

export function tenantHeaderFor(
  tenantId: string | undefined | null,
): Record<string, string> {
  const value = tenantId?.trim();
  return value && value !== DEFAULT_TENANT_ID ? { [TENANT_HEADER]: value } : {};
}
