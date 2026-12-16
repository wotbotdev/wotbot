import { NextRequest } from 'next/server';
import { startSignIn } from '../start';
export function GET(req: NextRequest) {
  return startSignIn(req, req.nextUrl.searchParams.get('tenant')?.trim() ?? '');
}
