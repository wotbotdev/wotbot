import { wotFetch } from '@/lib/wot-api';
export async function POST(
  _req: Request,
  { params }: { params: Promise<{ userId: string }> },
) {
  const { userId } = await params;
  if (!/^[a-f0-9-]{36}$/.test(userId))
    return new Response(null, { status: 400 });
  return wotFetch('/users/' + userId + '/reset-identity', { method: 'POST' });
}
