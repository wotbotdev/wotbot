'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { Building2, MoreHorizontal, Plus, Search, Trash2 } from 'lucide-react';
import { toast } from 'sonner';
import { ConfirmDialog } from '@/components/confirm-dialog';
import { useSession } from '@/components/session-provider';
import { selectWorkspace } from '@/components/tenant-workspace';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Input } from '@/components/ui/input';
import { platformRequest, usePlatformData } from './platform-api';
import type { Tenant, TenantData } from './tenant-types';

export function TenantsPanel() {
  const { login } = useSession();
  const { data, error, save, saving, refresh } =
    usePlatformData<TenantData>('tenants');
  const [query, setQuery] = useState('');
  // A partial index is in use and only retried now and then.
  const pending = data?.tenants.some(
    (t) =>
      t.sync_pending ||
      (!['ready', 'partial'].includes(t.index_status) && t.status === 'active'),
  );
  useEffect(() => {
    if (!pending) return;
    const timer = setInterval(refresh, 5000);
    return () => clearInterval(timer);
  }, [pending, refresh]);
  const search = query.trim().toLowerCase();
  const tenants = data?.tenants.filter(
    (t) => t.title.toLowerCase().includes(search) || t.id.includes(search),
  );
  return (
    <div className="space-y-5">
      <section className="flex flex-wrap items-end justify-between gap-4">
        <div className="space-y-1">
          <h1 className="text-3xl font-semibold tracking-tight">Tenants</h1>
          <p className="text-sm text-muted-foreground">
            Manage tenant settings, administrators and access.
          </p>
        </div>
        <Button asChild>
          <Link href="/platform/tenants/create">
            <Plus />
            New tenant
          </Link>
        </Button>
      </section>
      <Card className="rounded-md border-border/70 shadow-sm shadow-black/5">
        <CardContent className="space-y-4 md:px-5">
          <div className="relative max-w-xl">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              className="pl-9"
              type="search"
              aria-label="Search tenants"
              placeholder="Search by name or tenant ID"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          {error ? (
            <p role="alert">
              {error}{' '}
              <Button size="sm" variant="outline" onClick={refresh}>
                Retry
              </Button>
            </p>
          ) : !tenants ? (
            <p>Loading tenants…</p>
          ) : !tenants.length ? (
            <p>No matching tenants.</p>
          ) : null}
          <ul className="divide-y divide-border border-t border-border">
            {tenants?.map((tenant) => {
              const href = '/platform/tenants/' + tenant.id + '/edit';
              const active = tenant.status === 'active';
              return (
                <li
                  key={tenant.id}
                  className="flex flex-wrap items-center justify-between gap-4 py-4 last:pb-1"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <Building2 className="size-4 text-muted-foreground" />
                      <Link
                        href={href}
                        className="break-all font-semibold hover:underline"
                      >
                        {tenant.title}
                      </Link>
                      <Badge variant={active ? 'secondary' : 'outline'}>
                        {active ? 'Active' : 'Suspended'}
                      </Badge>
                      {login === 'oidc' && !tenant.oidc_provider && (
                        <Link
                          className="text-sm underline"
                          href={href + '?tab=authentication'}
                        >
                          Assign sign-in provider
                        </Link>
                      )}
                      {tenant.sync_pending && (
                        <Badge variant="outline" role="status">
                          Sync pending
                        </Badge>
                      )}
                    </div>
                    <div className="break-words text-sm text-muted-foreground">
                      <span className="break-all">{tenant.id}</span> ·{' '}
                      {tenant.inference_profile ?? 'Deployment default'} · Index{' '}
                      {tenant.index_status}
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button size="sm" variant="outline" asChild>
                      <Link href={href}>Manage</Link>
                    </Button>
                    <Button size="sm" variant="outline" asChild>
                      <Link href={href + '?tab=administrators'}>
                        Administrators
                      </Link>
                    </Button>
                    {login === 'none' && active && (
                      <Button
                        size="sm"
                        onClick={() => void selectWorkspace(tenant.id)}
                      >
                        Enter workspace
                      </Button>
                    )}
                    {tenant.id !== 'default' && (
                      <TenantActions
                        tenant={tenant}
                        saving={saving}
                        save={save}
                      />
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </CardContent>
      </Card>
    </div>
  );
}

function TenantActions({
  tenant,
  saving,
  save,
}: {
  tenant: Tenant;
  saving: boolean;
  save: (action: () => Promise<void>) => Promise<void>;
}) {
  const [confirm, setConfirm] = useState<'status' | 'delete'>();
  const active = tenant.status === 'active';
  const action = active ? 'Suspend' : 'Reactivate';
  const deleting = confirm === 'delete';
  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            size="icon-sm"
            variant="ghost"
            disabled={saving}
            aria-label={'More actions for ' + tenant.title}
          >
            <MoreHorizontal />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => setConfirm('status')}>
            {action}
          </DropdownMenuItem>
          <DropdownMenuItem
            variant="destructive"
            onSelect={() => setConfirm('delete')}
          >
            <Trash2 />
            Delete
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <ConfirmDialog
        open={!!confirm}
        onOpenChange={(open) => {
          if (!open) setConfirm(undefined);
        }}
        destructive={deleting}
        title={(deleting ? 'Delete' : action) + ' ' + tenant.title + '?'}
        description={
          deleting
            ? 'Remove active keys and resources first. Deleting the tenant permanently removes its conversations and revoked keys.'
            : active
              ? 'Access and automation will stop. Data and job definitions will be preserved.'
              : 'Access and future job runs will resume. Missed runs will be skipped.'
        }
        confirmLabel={deleting ? 'Delete tenant' : action}
        onConfirm={() =>
          save(async () => {
            await platformRequest(
              'tenants?id=' + tenant.id,
              deleting ? 'DELETE' : 'PATCH',
              deleting
                ? undefined
                : { status: active ? 'suspended' : 'active' },
            );
            toast.success(
              deleting
                ? 'Tenant deleted'
                : active
                  ? 'Tenant suspended'
                  : 'Tenant reactivated',
            );
          })
        }
      />
    </>
  );
}
