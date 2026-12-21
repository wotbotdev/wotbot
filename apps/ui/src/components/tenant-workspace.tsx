'use client';

import { ArrowLeft } from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { useSession } from '@/components/session-provider';

export async function selectWorkspace(id?: string) {
  const response = await fetch('/api/tenants', {
    method: id ? 'POST' : 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: id ? JSON.stringify({ id }) : undefined,
  }).catch(() => null);
  if (!response?.ok) {
    toast.error(
      id ? 'Cannot enter this workspace.' : 'Cannot leave this workspace.',
    );
    return;
  }
  window.location.assign(id ? '/' : '/platform');
}

export function WorkspaceBanner() {
  const { login, user } = useSession();
  if (login !== 'none' || user?.context !== 'tenant') return null;
  return (
    <div className="flex items-center justify-between gap-2 border-b bg-amber-50 px-3 text-xs text-amber-950 dark:bg-amber-950 dark:text-amber-100">
      <span className="truncate">
        Development · {user.tenant_title || user.tenant_id}
      </span>
      <Button size="sm" variant="ghost" onClick={() => void selectWorkspace()}>
        <ArrowLeft />
        Return to platform
      </Button>
    </div>
  );
}
