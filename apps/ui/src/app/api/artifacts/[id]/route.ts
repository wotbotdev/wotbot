import { fetchWotbot } from '@/lib/wotbot-backend';
import { PANEL_CSP } from '@/lib/panel-csp';
import { isPanelHostname } from '@/lib/panel-origin';

/**
 * Artifacts of code the agent ran, fetched through WoTBot: the UI stays off
 * the code executor's network, which executed code can reach.
 */
export async function GET(
  req: Request,
  { params }: { params: Promise<{ id: string }> },
) {
  const { id } = await params;
  if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,199}$/.test(id) || id.includes('..')) {
    return new Response('Invalid artifact id', { status: 400 });
  }

  // Charts and generated interfaces load from a panel host, an origin of its
  // own that never carries the app's session cookie, so the UI server asks for
  // them. `proxy.ts` only lets a panel host load the document it is named after,
  // whose ID is random, and WoTBot serves no exported files this way. Anywhere
  // else the browser's session counts.
  const host = req.headers.get('host') ?? new URL(req.url).host;
  const path = `/artifacts/${encodeURIComponent(id)}`;
  const res = isPanelHostname(host.split(':')[0].toLowerCase())
    ? await fetchWotbot(
        `/api/internal${path}`,
        { signal: req.signal },
        { asServer: true },
      )
    : await fetchWotbot(`/api${path}`, { signal: req.signal });
  if (!res.ok) {
    await res.body?.cancel();
    return new Response('Artifact not found or expired', {
      status: res.status,
      headers: {
        'cache-control': 'private, no-store, max-age=0',
      },
    });
  }

  const contentType =
    res.headers.get('content-type') || 'application/octet-stream';
  const headers: Record<string, string> = {
    'content-type': contentType,
    'cache-control': 'private, no-store, max-age=0',
    pragma: 'no-cache',
    'x-content-type-options': 'nosniff',
  };
  for (const name of [
    'content-disposition',
    'x-artifact-sha256',
    'x-artifact-expires-at',
  ]) {
    const value = res.headers.get(name);
    if (value) headers[name] = value;
  }
  // Generated HTML panels run untrusted code under the shared panel CSP.
  if (contentType.includes('text/html')) {
    headers['content-security-policy'] = PANEL_CSP;
  }

  return new Response(res.body, { headers });
}
