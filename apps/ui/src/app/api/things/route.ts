import { NextRequest, NextResponse } from 'next/server';
import { wotFetch } from '@/lib/wot-api';

export async function GET(req: NextRequest) {
  const { searchParams } = req.nextUrl;
  const query = searchParams.toString();
  const res = await wotFetch(`/things${query ? `?${query}` : ''}`);
  return NextResponse.json(await res.json(), { status: res.status });
}

export async function POST(req: NextRequest) {
  const body = await req.text();
  const query = req.nextUrl.searchParams.toString();
  const res = await wotFetch(`/things${query ? `?${query}` : ''}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body,
  });
  return NextResponse.json(await res.json(), { status: res.status });
}
