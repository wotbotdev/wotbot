import { createHmac } from 'node:crypto';
import { headers } from 'next/headers';
import { UI_ORIGIN, UI_SIGNATURE, UI_TENANT } from './tenant-routing';

/** The proxy replaces these headers before any route can read them. */
export async function uiContext(
  authorization?: string | null,
): Promise<Record<string, string>> {
  if (!process.env.WOTBOT_TENANT_ROUTING_FILE) return {};
  const request = await headers();
  const origin = request.get(UI_ORIGIN);
  if (!origin) return {};
  const tenant = request.get(UI_TENANT);
  const result: Record<string, string> = { [UI_ORIGIN]: origin };
  if (tenant) result[UI_TENANT] = tenant;
  if (authorization?.startsWith('Bearer wbs_')) {
    result[UI_SIGNATURE] = createHmac(
      'sha256',
      process.env.INTERNAL_API_KEY || '',
    )
      .update([origin, tenant ?? '', authorization.slice(7)].join('\n'))
      .digest('hex');
  }
  return result;
}
