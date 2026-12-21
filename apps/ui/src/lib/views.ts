import type { WotCapability } from '@/components/panels/web-interface-model';
import { backendUnavailableResponse, getWotbotUrl } from '@/lib/backend-env';

/**
 * View links: `/v/<token>` shows one panel, chart or picture of an agent
 * result without signing in. The token is the only credential. It is sent to
 * the backend as such and never combined with the browser's session or the
 * UI server's own key, so a view can do exactly what its token allows.
 */
const VIEW_TOKEN = /^wbv_[A-Za-z0-9_-]{1,700}\.[A-Za-z0-9_-]{43}$/;

export function isViewToken(token: string): boolean {
  return VIEW_TOKEN.test(token);
}

export interface ViewDescription {
  kind: 'panel' | 'plotly' | 'image';
  title: string;
  mimeType: string;
  createdAt: string;
  openUrl?: string | null;
  panel?: {
    id: string;
    capabilities: WotCapability[];
    canOperate: boolean;
  };
}

/** Call the backend with a view token, and nothing else, as the credential. */
export async function fetchWithView(
  token: string,
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  if (!isViewToken(token)) {
    return Response.json({ detail: 'Not found' }, { status: 404 });
  }
  const headers = new Headers(init.headers);
  headers.set('Authorization', `Bearer ${token}`);
  const wotbotUrl = getWotbotUrl();
  try {
    return await fetch(`${wotbotUrl}${path}`, {
      ...init,
      cache: 'no-store',
      headers,
    });
  } catch (error) {
    if (init.signal?.aborted) throw error;
    return backendUnavailableResponse('WoTBot backend', wotbotUrl, error);
  }
}

export async function describeView(
  token: string,
): Promise<ViewDescription | null> {
  const response = await fetchWithView(token, '/api/views/current');
  if (!response.ok) return null;
  return (await response.json()) as ViewDescription;
}

/**
 * Response headers of a view page.
 *
 * Views are made to be shown inside other sites (chat clients, MCP Apps
 * hosts), so they may be framed anywhere unless `VIEW_FRAME_ANCESTORS` says
 * otherwise. Framing grants nothing a link holder does not already have: the
 * token, not the visitor's cookies, carries the rights. `no-referrer` keeps the
 * token out of requests the page makes.
 */
export function viewPageHeaders(): Record<string, string> {
  const ancestors = (process.env.VIEW_FRAME_ANCESTORS || '*').trim() || '*';
  return {
    'Content-Security-Policy': `frame-ancestors ${ancestors}`,
    'Referrer-Policy': 'no-referrer',
    'Cache-Control': 'private, no-store',
    'X-Robots-Tag': 'noindex',
  };
}
