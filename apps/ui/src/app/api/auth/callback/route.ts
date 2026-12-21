import { NextRequest } from 'next/server';
import { completeSignIn } from '../complete';
export function GET(req: NextRequest) {
  return completeSignIn(req, 'legacy');
}
