import { NextRequest } from 'next/server';
import { startSignIn } from '@/app/api/auth/start';
export function GET(req: NextRequest) {
  return startSignIn(req, null);
}
