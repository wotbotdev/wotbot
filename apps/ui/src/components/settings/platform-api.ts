import { useCallback, useEffect, useState } from 'react';
import { toast } from 'sonner';

export async function platformRequest<T>(
  path: string,
  method = 'GET',
  body?: unknown,
): Promise<T> {
  const response = await fetch('/api/admin/' + path, {
    method,
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const result = response.status === 204 ? null : await response.json();
  if (!response.ok)
    throw new Error(
      typeof result?.detail === 'string'
        ? result.detail
        : (result?.detail?.[0]?.msg ?? 'Request failed'),
    );
  return result;
}

export function usePlatformData<T>(path: string) {
  const [result, setResult] = useState<{
    path: string;
    data?: T;
    error?: string;
  }>();
  const [version, setVersion] = useState(0);
  const refresh = useCallback(() => setVersion((v) => v + 1), []);
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    let live = true;
    platformRequest<T>(path)
      .then((data) => {
        if (live) setResult({ path, data });
      })
      .catch((error) => {
        if (live) setResult({ path, error: error.message });
      });
    return () => {
      live = false;
    };
  }, [path, version]);
  async function save(action: () => Promise<void>) {
    setSaving(true);
    try {
      await action();
      refresh();
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : 'Could not save changes',
      );
    } finally {
      setSaving(false);
    }
  }
  return {
    data: result?.path === path ? result.data : undefined,
    error: result?.path === path ? result.error : undefined,
    saving,
    save,
    refresh,
  };
}
