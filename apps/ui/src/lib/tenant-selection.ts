import { isEmbedPath } from '@/lib/embed';

// Development only. Even the default workspace must be selected explicitly.
export const TENANT_COOKIE = 'wotbot-dev-tenant';
export const TENANT_HEADER = 'X-WoTBot-Tenant';

export function tenantHeaderFor(
  tenantId: string | undefined | null,
  mode: 'oidc' | 'none' | null,
): Record<string, string> {
  if (mode !== 'none') return {};
  const value = tenantId?.trim();
  return value && /^[a-z0-9][a-z0-9_-]{0,62}$/.test(value)
    ? { [TENANT_HEADER]: value }
    : {};
}

export function isPlatformPath(pathname: string | null) {
  return (
    pathname === '/platform' || pathname?.startsWith('/platform/') === true
  );
}

export function sessionRedirect(
  pathname: string | null,
  context: 'platform' | 'tenant' | undefined,
) {
  if (!pathname || pathname === '/login' || !context) return null;
  if (isEmbedPath(pathname)) return null;
  if (context === 'platform' && !isPlatformPath(pathname)) return '/platform';
  if (context === 'tenant' && isPlatformPath(pathname)) return '/';
  return null;
}
