import { NextResponse, type NextRequest } from 'next/server';

import { getWotbotUrl } from '@/lib/backend-env';
import { TENANT_HEADER } from '@/lib/tenant-selection';
import {
  resolveRoute,
  restrictedPath,
  type TenantRoutes,
  UI_ORIGIN,
  UI_TENANT,
  UI_SIGNATURE,
} from '@/lib/tenant-routing';
import {
  isPanelHostname,
  panelFrameSource,
  toPanelLabel,
} from '@/lib/panel-origin';
import { frameAncestors } from '@/lib/embed';
import { viewPageHeaders } from '@/lib/views';

/**
 * Keeps the app off the panel origins.
 *
 * Panels are served by this same app under a different host, which means a
 * panel's own origin also answers `/api/things`, `/api/keys` and every other
 * route -- and from inside the panel those are *same-origin* requests. The
 * panel CSP has no `'self'` in `connect-src`, so the browser already blocks
 * that, but relying on one control for something this sharp is a bad trade.
 *
 * On a panel host only the two document routes exist. Everything else 404s, so
 * a CSP mistake alone cannot expose the API. Device access stays where it
 * belongs: the capability-checked `window.wot` bridge, which is postMessage and
 * therefore governed by neither CSP nor this.
 */
const PANEL_DOCUMENT_ROUTES = [
  /^\/api\/panels\/([^/]+)\/render$/,
  // A chart view, on the host named after its token.
  /^\/api\/views\/([^/]+)\/document$/,
];

const STATE_CHANGING_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

/**
 * A state-changing API call that the browser says came from another origin.
 *
 * With sign-in on, the session cookie rides along on every request the
 * browser sends here -- including ones a page elsewhere starts. `SameSite`
 * stops other sites, but not panel hosts: they are subdomains of the app and
 * so the *same site*. `Sec-Fetch-Site` tells origins apart. Requests without
 * it do not come from a browser, so they carry no one's cookie.
 */
function isCrossOriginWrite(request: NextRequest): boolean {
  if (
    !STATE_CHANGING_METHODS.has(request.method) ||
    !request.nextUrl.pathname.startsWith('/api/')
  ) {
    return false;
  }
  const site = request.headers.get('sec-fetch-site');
  return site !== null && site !== 'same-origin';
}

// The API validates the deployment file at startup. Keep its non-secret
// routing table in memory and retry if the API was still starting.
let routing: Promise<TenantRoutes> | undefined;
async function loadRoutes(): Promise<TenantRoutes> {
  const response = await fetch(getWotbotUrl() + '/api/auth/routing', {
    headers: { Authorization: 'Bearer ' + process.env.INTERNAL_API_KEY },
    signal: AbortSignal.timeout(5000),
    redirect: 'error',
  });
  if (!response.ok) throw new Error('Cannot read tenant routing');
  const config = await response.json();
  if (
    !config?.central ||
    !config.domains ||
    !Array.isArray(config.proxy_domains)
  )
    throw new Error('Missing tenant routing');
  return config;
}

async function appRequest(request: NextRequest) {
  const headers = new Headers(request.headers);
  for (const header of [UI_ORIGIN, UI_TENANT, UI_SIGNATURE, TENANT_HEADER])
    headers.delete(header);
  if (
    process.env.WOTBOT_TENANT_ROUTING_FILE &&
    process.env.WOTBOT_AUTH_MODE !== 'development'
  ) {
    let routes;
    try {
      routing ??= loadRoutes();
      routes = await routing;
    } catch {
      routing = undefined;
      return new NextResponse('Sign-in unavailable', { status: 503 });
    }
    const route = resolveRoute(routes, request.headers);
    if (typeof route === 'number')
      return new NextResponse('Access denied', { status: route });
    headers.set(UI_ORIGIN, route.origin);
    if (route.tenant) {
      const { pathname, searchParams } = request.nextUrl;
      if (restrictedPath(pathname))
        return new NextResponse('Not found', { status: 404 });
      headers.set(UI_TENANT, route.tenant);
      if (
        pathname === '/login' &&
        request.method === 'GET' &&
        !searchParams.has('error') &&
        !searchParams.has('signedOut')
      ) {
        const query = new URLSearchParams({
          returnTo: searchParams.get('returnTo') ?? '/',
        });
        return new NextResponse(null, {
          status: 303,
          headers: {
            Location: route.origin + '/api/auth/login?' + query,
            'Cache-Control': 'no-store',
          },
        });
      }
    }
  }
  return NextResponse.next({ request: { headers } });
}

export async function proxy(request: NextRequest) {
  if (isCrossOriginWrite(request)) {
    return NextResponse.json(
      { detail: 'Cross-origin request rejected' },
      { status: 403 },
    );
  }

  // The Host header, not `nextUrl.hostname`: the latter comes from the server's
  // own base URL and stays "localhost" no matter which host was asked for,
  // which would quietly disable this whole guard.
  const host = request.headers.get('host') ?? request.nextUrl.hostname;
  const hostname = host.split(':')[0].toLowerCase();

  if (!isPanelHostname(hostname)) {
    const response = await appRequest(request);
    // `frame-src` also holds for where a panel navigates its own frame. Without
    // it a panel could send what it read to any site in an address.
    response.headers.set(
      'Content-Security-Policy',
      `frame-ancestors ${frameAncestors(request.nextUrl.pathname)}; ` +
        `frame-src ${panelFrameSource(host.toLowerCase())}`,
    );
    if (request.nextUrl.pathname.startsWith('/v/')) {
      for (const [name, value] of Object.entries(viewPageHeaders())) {
        response.headers.set(name, value);
      }
    }
    return response;
  }

  // The host must match the document it is asking for. Without this every panel
  // host serves every document, so one panel could load another's output as a
  // same-origin image and read the pixels back off a canvas.
  const label = hostname.split('.')[0];
  const isOwnDocument = PANEL_DOCUMENT_ROUTES.some((route) => {
    const match = route.exec(request.nextUrl.pathname);
    return match ? toPanelLabel(decodeURIComponent(match[1])) === label : false;
  });

  return isOwnDocument
    ? NextResponse.next()
    : new NextResponse('Not found', { status: 404 });
}

export const config = {
  // Static assets are served from the app origin, so the panel host never needs
  // them; excluding them keeps this off the hot path for normal traffic.
  matcher: '/((?!_next/static|_next/image).*)',
};
