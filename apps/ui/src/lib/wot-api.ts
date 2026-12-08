import { browserAuthorization } from '@/lib/backend-auth';
import { backendUnavailableResponse, getWotApiUrl } from '@/lib/backend-env';
import { tenantHeaders } from '@/lib/tenant';
import type { BackendCallOptions } from '@/lib/wotbot-backend';

export async function wotFetch(
  path: string,
  init: RequestInit = {},
  { asServer = false }: BackendCallOptions = {},
): Promise<Response> {
  const base = getWotApiUrl();
  const serverToken =
    process.env.WOT_REGISTRY_TOKEN || process.env.INIT_ADMIN_TOKEN || '';
  const authorization = asServer
    ? serverToken
      ? `Bearer ${serverToken}`
      : null
    : await browserAuthorization(serverToken);
  try {
    return await fetch(`${base}${path}`, {
      ...init,
      headers: {
        Accept: 'application/json',
        ...(authorization ? { Authorization: authorization } : {}),
        ...(asServer ? {} : await tenantHeaders()),
        ...(init.headers instanceof Headers
          ? Object.fromEntries(init.headers.entries())
          : (init.headers ?? {})),
      },
    });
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
