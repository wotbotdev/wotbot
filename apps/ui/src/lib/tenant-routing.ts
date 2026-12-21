import { TENANT_HEADER } from './tenant-selection';

export const UI_ORIGIN = 'X-WoTBot-UI-Origin';
export const UI_TENANT = 'X-WoTBot-UI-Tenant';
export const UI_SIGNATURE = 'X-WoTBot-UI-Signature';

export interface TenantRoutes {
  central: string;
  domains: Record<string, string>;
  proxy_domains: string[];
}

// Match the request authority against configured origins. Forwarded host and
// scheme headers never supply a callback URL.
export function resolveRoute(routes: TenantRoutes, headers: Headers) {
  const host = headers.get('host')?.toLowerCase();
  const selected = headers.get(TENANT_HEADER);
  const scheme = new URL(routes.central).protocol;
  if (!host) return 404;
  const authority = host.replace(scheme === 'https:' ? /:443$/ : /:80$/, '');
  const origin = scheme + '//' + authority;
  if (origin === routes.central)
    return selected === null ? { origin, tenant: null } : 403;
  const fixed = routes.domains[origin];
  if (fixed)
    return selected === null || selected === fixed
      ? { origin, tenant: fixed }
      : 403;
  if (!routes.proxy_domains.includes(origin)) return 404;
  return selected && /^[a-z0-9][a-z0-9_-]{0,62}$/.test(selected)
    ? { origin, tenant: selected }
    : 403;
}

export function restrictedPath(path: string) {
  return /^\/(?:platform|api\/(?:admin|config|tenants))(?:\/|$)/.test(path);
}
