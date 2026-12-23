/**
 * Whether the browser says that a request came from another origin.
 *
 * `Sec-Fetch-Site` tells, but browsers leave it out on plain HTTP. There,
 * `Origin` does, which they send with every write. Requests with neither do not
 * come from a browser, so they carry no one's cookie.
 */
export function isFromOtherOrigin(
  headers: Headers,
  publicOrigin: string | undefined = process.env.PUBLIC_UI_ORIGIN,
): boolean {
  const site = headers.get('sec-fetch-site');
  if (site !== null) return site !== 'same-origin';
  const origin = headers.get('origin');
  if (origin === null) return false;
  // A reverse proxy may have replaced the host. No page can set these headers.
  const own = [
    headers.get('host'),
    headers.get('x-forwarded-host'),
    hostOf(publicOrigin),
  ];
  const host = hostOf(origin);
  return host === null || !own.some((name) => name?.toLowerCase() === host);
}

function hostOf(origin: string | undefined): string | null {
  try {
    return origin ? new URL(origin).host : null;
  } catch {
    return null; // such as "null", for sandboxed pages
  }
}
