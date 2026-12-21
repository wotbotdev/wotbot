/** Passes a backend response on to the browser: status, type and body only. */
export async function relay(res: Response): Promise<Response> {
  if (res.status === 204) return new Response(null, { status: 204 });
  return new Response(await res.text(), {
    status: res.status,
    headers: {
      'Content-Type': res.headers.get('content-type') || 'application/json',
    },
  });
}
