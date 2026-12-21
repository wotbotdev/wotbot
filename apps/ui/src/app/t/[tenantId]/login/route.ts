import { NextRequest } from 'next/server';
import { startSignIn } from '@/app/api/auth/start';
export async function GET(
  req: NextRequest,
  { params }: { params: Promise<{ tenantId: string }> },
) {
  return startSignIn(req, (await params).tenantId);
}
