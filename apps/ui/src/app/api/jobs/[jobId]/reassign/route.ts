import { NextRequest } from 'next/server';
import { wotFetch } from '@/lib/wot-api';

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ jobId: string }> },
) {
  const { jobId } = await context.params;
  return wotFetch('/tenant/jobs/' + encodeURIComponent(jobId) + '/reassign', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: await request.text(),
  });
}
