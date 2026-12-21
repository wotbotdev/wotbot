import { NextRequest } from 'next/server';
import { completeSignIn } from '../../complete';
import { signInFailed } from '../../redirect';
export async function GET(
  req: NextRequest,
  { params }: { params: Promise<{ providerId: string }> },
) {
  const { providerId } = await params;
  if (providerId === 'legacy' || !/^[a-z0-9][a-z0-9_-]{0,62}$/.test(providerId))
    return signInFailed('failed');
  return completeSignIn(req, providerId);
}
