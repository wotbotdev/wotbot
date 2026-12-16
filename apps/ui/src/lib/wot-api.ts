import { uiContext } from '@/lib/ui-context';
import { browserAuthorization } from '@/lib/backend-auth';
import { backendUnavailableResponse, getWotApiUrl } from '@/lib/backend-env';
import { tenantHeaders } from '@/lib/tenant';
import { TENANT_HEADER } from '@/lib/tenant-selection';

export async function wotFetch(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  const base = getWotApiUrl();
  const headers = new Headers(init.headers);
  const selected = headers.has(TENANT_HEADER)
    ? null
    : (await tenantHeaders())[TENANT_HEADER];
  headers.delete(TENANT_HEADER);
  if (selected) {
    headers.set(TENANT_HEADER, selected);
    headers.set('X-WoTBot-Development', 'workspace');
  }
  const authorization = await browserAuthorization(
    selected
      ? process.env.INTERNAL_API_KEY || ''
      : process.env.INIT_ADMIN_TOKEN || process.env.WOT_REGISTRY_TOKEN || '',
  );
  for (const [key, value] of Object.entries(await uiContext(authorization)))
    headers.set(key, value);
  if (authorization) headers.set('Authorization', authorization);
  if (!headers.has('Accept')) headers.set('Accept', 'application/json');
  try {
    return await fetch(`${base}${path}`, { ...init, headers });
  } catch (error) {
    return backendUnavailableResponse('WoT API', base, error);
  }
}

export async function wotJson<T = unknown>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const res = await wotFetch(path, init);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(
      (body as { detail?: string }).detail || `Request failed (${res.status})`,
    );
  }
  return res.json();
}
