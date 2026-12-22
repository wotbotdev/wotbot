/** Pages shown inside other sites that use the visitor's own sign-in. */
export function isEmbedPath(pathname: string | null | undefined): boolean {
  return pathname?.startsWith('/embed/') ?? false;
}

/** The address of an embedded panel; hosts use the same form. */
export function embedPath(panelId: string, tenantId?: string): string {
  const query = tenantId ? `?tenant=${encodeURIComponent(tenantId)}` : '';
  return `/embed/panels/${encodeURIComponent(panelId)}${query}`;
}

export type Shared = { kind: 'thing' | 'panel'; id: string };

/** The address of an embedded sharing dialog; hosts use the same form. */
export function sharePath({ kind, id }: Shared, tenantId?: string): string {
  const query = new URLSearchParams({ [kind]: id });
  if (tenantId) query.set('tenant', tenantId);
  return `/embed/share?${query}`;
}

/**
 * Where a sign-in without any page of the provider starts. Providers refuse to
 * show their sign-in page in a frame, but can confirm someone who is already
 * signed in with them by redirects alone.
 */
export function quietSignInHref(returnTo: string, tenantId: string): string {
  const query = new URLSearchParams({ quiet: '1', tenant: tenantId, returnTo });
  return `/api/auth/login?${query}`;
}

/** Back to the embedded page after a quiet sign-in did not work. */
export function quietSignInFailed(returnTo: string): string {
  const separator = returnTo.includes('?') ? '&' : '?';
  return `${returnTo}${separator}signIn=failed`;
}

/**
 * Who may show a page in a frame.
 *
 * Embedded panels act with the visitor's sign-in, so only the sites named in
 * `EMBED_FRAME_ANCESTORS` may: any other could put one under its own page and
 * have people press its buttons. Views are made to be shown inside chat
 * clients and MCP Apps hosts, so any site may unless `VIEW_FRAME_ANCESTORS`
 * says otherwise. Framing one grants nothing its link does not already.
 * Nothing else of the UI is made to be framed.
 */
export function frameAncestors(pathname: string): string {
  if (pathname.startsWith('/v/')) {
    return (process.env.VIEW_FRAME_ANCESTORS || '').trim() || '*';
  }
  const embedders = (process.env.EMBED_FRAME_ANCESTORS || '').trim();
  return isEmbedPath(pathname) && embedders ? `'self' ${embedders}` : "'self'";
}
