import { fetchWotbot } from '@/lib/wotbot-backend';
import { PANEL_CSP } from '@/lib/panel-csp';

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

  const res = await fetchWotbot(`/api/artifacts/${encodeURIComponent(id)}`, {
    signal: req.signal,
  });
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
