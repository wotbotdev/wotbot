import assert from 'node:assert/strict';
import test from 'node:test';

import {
  normalizeRunCodeResult,
  formatArtifactSummary,
} from '../components/wotbot/chat-tool-call-model';
import { latestTurnArtifacts } from '../components/wotbot/assistant/artifacts';
import { normalizeJobCodeResult } from './job-code-result';
import { GET } from '../app/api/artifacts/[id]/route';

const file = {
  id: 'file-first.csv',
  kind: 'file' as const,
  ref: 'file_1',
  filename: 'data.csv',
  mime_type: 'text/csv',
  size_bytes: 10,
  sha256: 'digest',
  expires_at: '2026-09-15T12:00:00Z',
};

test('chat and job results preserve downloadable file metadata', () => {
  const result = { artifacts: [file] };
  assert.deepEqual(normalizeRunCodeResult(JSON.stringify(result)).artifacts, [
    file,
  ]);
  assert.deepEqual(normalizeJobCodeResult({ response: result }).artifacts, [
    file,
  ]);
  assert.equal(formatArtifactSummary([file]), '1 file');
  assert.deepEqual(
    normalizeJobCodeResult({
      response: { files: [file], images: ['chart.png'] },
    }).artifacts,
    [{ kind: 'image', ref: 'image_1', filename: 'chart.png' }, file],
  );
});

test('live mode keeps distinct exports with the same display filename', () => {
  const files = [file, { ...file, id: 'file-second.csv', ref: 'file_2' }];
  assert.deepEqual(
    latestTurnArtifacts([
      { type: 'human', content: 'Export both datasets' },
      {
        type: 'tool',
        content: JSON.stringify({ artifacts: [...files, file] }),
      },
    ]),
    files,
  );
});

test('invalid file identities cannot become download links', () => {
  for (const id of [
    '',
    '../secret',
    'file-a/../secret',
    'file-a..csv',
    `file-${'a'.repeat(196)}`,
    'https://external.test/file',
  ]) {
    assert.deepEqual(
      normalizeRunCodeResult({ artifacts: [{ ...file, id }] }).artifacts,
      [],
    );
  }
});

test('artifact proxy streams original bytes and preserves attachment headers', async (t) => {
  const bytes = new Uint8Array([0, 255, 1, 13, 10]);
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(bytes);
      controller.close();
    },
  });
  const upstream = new Response(stream, {
    headers: {
      'content-type': 'application/octet-stream',
      'content-disposition': 'attachment; filename="data.bin"',
      'x-artifact-sha256': 'digest',
      'x-artifact-expires-at': file.expires_at,
    },
  });
  // A proxy that buffers the response would invoke this method.
  t.mock.method(upstream, 'arrayBuffer', () => {
    throw new Error('must stream');
  });
  // The proxy asks WoTBot whether sign-in is on, then for the artifact.
  const fetch = t.mock.method(globalThis, 'fetch', async (input: unknown) =>
    String(input).endsWith('/api/auth/config')
      ? Response.json({ login: 'none' })
      : upstream,
  );
  const response = await GET(
    new Request('http://ui.test/api/artifacts/file-first.csv'),
    { params: Promise.resolve({ id: file.id }) },
  );
  assert.equal(
    response.headers.get('content-disposition'),
    'attachment; filename="data.bin"',
  );
  assert.equal(response.headers.get('x-artifact-sha256'), 'digest');
  assert.equal(response.headers.get('x-artifact-expires-at'), file.expires_at);
  assert.match(response.headers.get('cache-control') ?? '', /no-store/);
  assert.deepEqual(new Uint8Array(await response.arrayBuffer()), bytes);
  const artifactCalls = fetch.mock.calls.map((call) =>
    String(call.arguments[0]),
  );
  // Through WoTBot, never the code executor.
  assert.deepEqual(
    artifactCalls.filter((url) => !url.endsWith('/api/auth/config')),
    ['http://wotbot:8123/api/artifacts/' + encodeURIComponent(file.id)],
  );
});

test('panel hosts load documents as the UI server, other hosts as the browser', async (t) => {
  // Past the sign-in mode an earlier test left cached.
  t.mock.timers.enable({ apis: ['Date'], now: Date.now() + 60_000 });
  const requests: { url: string; authorization: string | null }[] = [];
  t.mock.method(
    globalThis,
    'fetch',
    async (input: unknown, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/auth/config')) {
        return Response.json({ login: 'oidc' });
      }
      requests.push({
        url,
        authorization: new Headers(init?.headers).get('authorization'),
      });
      return new Response('<html></html>', {
        headers: { 'content-type': 'text/html' },
      });
    },
  );
  const load = (host: string) =>
    GET(
      new Request('http://ui.test/api/artifacts/chart.json', {
        headers: { host },
      }),
      { params: Promise.resolve({ id: 'chart.json' }) },
    );

  // A panel host never carries the session cookie.
  const response = await load('chart-json-1.panels.app.test:3000');
  assert.equal(response.status, 200);
  assert.match(response.headers.get('content-security-policy') ?? '', /./);
  await load('app.test');
  assert.deepEqual(
    requests.map((request) => request.url),
    [
      'http://wotbot:8123/api/internal/artifacts/chart.json',
      'http://wotbot:8123/api/artifacts/chart.json',
    ],
  );
  // The server's own key must never stand in for a browser elsewhere.
  assert.equal(requests[1].authorization, null);
});

test('artifact proxy rejects traversal before fetching and explains expired files', async (t) => {
  const fetch = t.mock.method(
    globalThis,
    'fetch',
    async () => new Response('missing', { status: 404 }),
  );
  const request = new Request('http://ui.test/api/artifacts/file-first.csv');
  const invalid = await GET(request, { params: Promise.resolve({ id: '..' }) });
  assert.equal(invalid.status, 400);
  assert.equal(fetch.mock.callCount(), 0);
  const missing = await GET(request, {
    params: Promise.resolve({ id: file.id }),
  });
  assert.equal(missing.status, 404);
  assert.match(await missing.text(), /expired/);
});
