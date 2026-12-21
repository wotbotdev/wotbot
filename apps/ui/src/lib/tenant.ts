import { getLoginMode } from '@/lib/backend-auth';
import { cookies } from 'next/headers';

import { TENANT_COOKIE, tenantHeaderFor } from '@/lib/tenant-selection';

/** Header that tells the backend which tenant this request acts in. */
export async function tenantHeaders(): Promise<Record<string, string>> {
  const mode = await getLoginMode();
  try {
    const store = await cookies();
    return tenantHeaderFor(store.get(TENANT_COOKIE)?.value, mode);
  } catch {
    // Called outside a request (no cookies available): no workspace selected.
    return {};
  }
}
