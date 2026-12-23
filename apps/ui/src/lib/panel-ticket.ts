import {
  createCipheriv,
  createDecipheriv,
  createHmac,
  randomBytes,
} from 'node:crypto';

// Only the UI server sees the credential. The untrusted iframe can see its own
// URL, so give it a short-lived, panel-specific document ticket instead.
function ticketKey() {
  const secret = process.env.INTERNAL_API_KEY;
  if (!secret) throw new Error('Panel rendering needs INTERNAL_API_KEY');
  return createHmac('sha256', secret)
    .update('wotbot:panel-document:v1')
    .digest();
}

export function panelTicket(id: string, viewToken: string | null = null) {
  const iv = randomBytes(12);
  const cipher = createCipheriv('aes-256-gcm', ticketKey(), iv);
  cipher.setAAD(Buffer.from(id));
  const body = cipher.update(JSON.stringify([Date.now() + 60_000, viewToken]));
  return Buffer.concat([
    iv,
    body,
    cipher.final(),
    cipher.getAuthTag(),
  ]).toString('base64url');
}

export function readPanelTicket(id: string, value: string | null) {
  if (!value || value.length > 2048) return null;
  try {
    const bytes = Buffer.from(value, 'base64url');
    const cipher = createDecipheriv(
      'aes-256-gcm',
      ticketKey(),
      bytes.subarray(0, 12),
    );
    cipher.setAAD(Buffer.from(id));
    cipher.setAuthTag(bytes.subarray(-16));
    const body = Buffer.concat([
      cipher.update(bytes.subarray(12, -16)),
      cipher.final(),
    ]);
    const [expires, viewToken] = JSON.parse(body.toString());
    if (expires <= Date.now()) return null;
    return { viewToken: viewToken as string | null };
  } catch {
    return null;
  }
}
