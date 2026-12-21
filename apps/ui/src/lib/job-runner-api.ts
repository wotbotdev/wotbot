import { uiContext } from '@/lib/ui-context';
import { browserAuthorization } from '@/lib/backend-auth';
import { backendUnavailableResponse, getJobRunnerUrl } from '@/lib/backend-env';
import { tenantHeaders } from '@/lib/tenant';

export async function jobRunnerFetch(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  const base = getJobRunnerUrl();
  const authorization = await browserAuthorization(
    process.env.INTERNAL_API_KEY || '',
  );

  try {
    return await fetch(`${base}${path}`, {
      ...init,
      headers: {
        Accept: 'application/json',
        ...(authorization ? { Authorization: authorization } : {}),
        ...(await tenantHeaders()),
        ...(init.headers instanceof Headers
          ? Object.fromEntries(init.headers.entries())
          : (init.headers ?? {})),
        ...(await uiContext(authorization)),
      },
    });
  } catch (error) {
    return backendUnavailableResponse('Job service', base, error);
  }
}
