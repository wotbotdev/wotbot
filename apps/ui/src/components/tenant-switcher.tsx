'use client';

import { useEffect, useState } from 'react';
import { toast } from 'sonner';

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';

interface TenantList {
  enabled: boolean;
  current: string;
  items: { id: string; title: string }[];
}

/**
 * Picks the tenant (use case) the UI works in. Catalog pages, chats and
 * the agent then only see that tenant. Hidden when the backend has no
 * tenants or only the default one.
 */
export function TenantSwitcher() {
  const [list, setList] = useState<TenantList | null>(null);
  const [switching, setSwitching] = useState(false);

  useEffect(() => {
    fetch('/api/tenants')
      .then((res) => (res.ok ? res.json() : null))
      .then((body: TenantList | null) => setList(body))
      .catch(() => setList(null));
  }, []);

  if (!list?.enabled || list.items.length < 2) {
    return null;
  }

  async function select(id: string) {
    setSwitching(true);
    const res = await fetch('/api/tenants', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id }),
    });
    if (!res.ok) {
      setSwitching(false);
      toast.error('Could not switch the tenant.');
      return;
    }
    // Start fresh: chats, Things and caches all belong to the old tenant.
    window.location.assign('/');
  }

  return (
    <div className="px-2 pb-1 group-data-[collapsible=icon]:hidden">
      <span className="mb-1 block text-xs text-muted-foreground">Use case</span>
      <Select value={list.current} onValueChange={select} disabled={switching}>
        <SelectTrigger size="sm" className="w-full" aria-label="Tenant">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {list.items.map((tenant) => (
            <SelectItem key={tenant.id} value={tenant.id}>
              {tenant.title}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}
