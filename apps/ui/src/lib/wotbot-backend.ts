import { uiContext } from '@/lib/ui-context';
import { browserAuthorization } from '@/lib/backend-auth';
import { backendUnavailableResponse, getWotbotUrl } from '@/lib/backend-env';
import { tenantHeaders } from '@/lib/tenant';

const internalApiKey = process.env.INTERNAL_API_KEY || '';

export interface BackendCallOptions {
  /**
   * Act as the UI server itself instead of the browser: for calls no user can
   * make (starting a sign-in) or that never carry a user (panel hosts).
   */
  asServer?: boolean;
}

/** Authorization and tenant headers for a call on the browser's behalf. */
export async function wotbotBrowserHeaders(): Promise<Record<string, string>> {
  const authorization = await browserAuthorization(internalApiKey);
  return {
    ...(authorization ? { Authorization: authorization } : {}),
    ...(await tenantHeaders()),
    ...(await uiContext(authorization)),
  };
}

async function buildHeaders(
  headers: HeadersInit | undefined,
  { asServer = false }: BackendCallOptions,
) {
  const merged = new Headers(headers);
  const own = asServer
    ? internalApiKey
      ? { Authorization: 'Bearer ' + internalApiKey, ...(await uiContext()) }
      : {}
    : await wotbotBrowserHeaders();
  for (const [name, value] of Object.entries(own)) {
    merged.set(name, value);
  }
  return merged;
}

export async function fetchWotbot(
  path: string,
  init: RequestInit = {},
  options: BackendCallOptions = {},
) {
  const wotbotUrl = getWotbotUrl();

  try {
    return await fetch(`${wotbotUrl}${path}`, {
      ...init,
      cache: init.cache ?? 'no-store',
      headers: await buildHeaders(init.headers, options),
    });
  } catch (error) {
    if (init.signal?.aborted) {
      throw error;
    }
    return backendUnavailableResponse('WoTBot backend', wotbotUrl, error);
  }
}

export async function proxyWotbotJson(path: string, init: RequestInit = {}) {
  const response = await fetchWotbot(path, init);
  const body = await response.text();
  return new Response(body, {
    status: response.status,
    headers: {
      'Content-Type':
        response.headers.get('content-type') || 'application/json',
    },
  });
}
