'use client';

import { useState } from 'react';
import { Copy } from 'lucide-react';
import { toast } from 'sonner';
import { ConfirmDialog } from '@/components/confirm-dialog';
import { Card, CardContent } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { platformRequest, usePlatformData } from './platform-api';
import type { TenantData } from './tenant-types';

export function ProfilesPanel() {
  const { data, error } = usePlatformData<TenantData>('tenants');
  return (
    <div className="space-y-5">
      <header className="space-y-1">
        <h1 className="text-3xl font-semibold tracking-tight">
          Inference profiles
        </h1>
        <p className="text-sm text-muted-foreground">
          Operators configure models and credentials at deployment. Assign a
          profile in tenant settings.
        </p>
      </header>
      <Card className="rounded-md border-border/70 shadow-sm shadow-black/5">
        <CardContent className="divide-y divide-border">
          {!data && <p>{error || 'Loading profiles…'}</p>}
          {data &&
            [null, ...data.profiles].map((profile) => {
              const tenants = data.tenants.filter(
                (t) => t.inference_profile === (profile?.name ?? null),
              );
              return (
                <div
                  key={profile?.name ?? ''}
                  className="space-y-1 py-3 text-sm"
                >
                  <h3 className="font-semibold">
                    {profile?.name ?? 'Deployment default'}
                  </h3>
                  {profile && (
                    <p>
                      Chat · {profile.model} &nbsp; Embeddings ·{' '}
                      {profile.embedding_model}
                    </p>
                  )}
                  <p className="text-muted-foreground">
                    {tenants.map((t) => t.title).join(', ') ||
                      'No tenants assigned'}
                  </p>
                </div>
              );
            })}
        </CardContent>
      </Card>
    </div>
  );
}

type PlatformKey = {
  id: string;
  name: string;
  key_prefix: string;
  bootstrap: boolean;
  expires_at: string | null;
  last_used_at: string | null;
};
export function PlatformKeysPanel() {
  const path = 'platform/keys';
  const { data, error, saving, save } = usePlatformData<{
    items: PlatformKey[];
  }>(path);
  const [secret, setSecret] = useState('');
  return (
    <div className="space-y-5">
      <header className="space-y-1">
        <h1 className="text-3xl font-semibold tracking-tight">Platform keys</h1>
        <p className="text-sm text-muted-foreground">
          These keys manage the platform. Create integration keys in the tenant
          workspace.
        </p>
      </header>
      <Card className="rounded-md border-border/70 shadow-sm shadow-black/5">
        <CardContent className="space-y-5">
          {secret ? (
            <div className="space-y-3 rounded-lg border border-border p-4 text-sm">
              <p>Copy this key now. It will only be shown once.</p>
              <code className="block break-all">{secret}</code>
              <div className="flex gap-2">
                <Button
                  size="sm"
                  onClick={() =>
                    void navigator.clipboard
                      .writeText(secret)
                      .then(() => toast.success('Key copied'))
                      .catch(() => toast.error('Copy the key manually.'))
                  }
                >
                  <Copy />
                  Copy
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => setSecret('')}
                >
                  Done
                </Button>
              </div>
            </div>
          ) : (
            <form
              className="flex flex-wrap items-end gap-3 text-sm"
              onSubmit={(e) => {
                e.preventDefault();
                const fields = new FormData(e.currentTarget);
                const expires = fields.get('expires') as string;
                void save(async () => {
                  const result = await platformRequest<{ raw_key: string }>(
                    path,
                    'POST',
                    {
                      name: fields.get('name'),
                      expires_at: expires
                        ? new Date(expires).toISOString()
                        : null,
                    },
                  );
                  setSecret(result.raw_key);
                });
              }}
            >
              <label className="flex-1 space-y-1">
                Key name
                <Input
                  name="name"
                  required
                  maxLength={128}
                  placeholder="Provisioning service"
                />
              </label>
              <label className="space-y-1">
                Expires (optional)
                <Input name="expires" type="datetime-local" />
              </label>
              <Button disabled={saving}>Create key</Button>
            </form>
          )}
          {!data ? (
            <p>{error || 'Loading keys…'}</p>
          ) : !data.items.length ? (
            <p>No active keys.</p>
          ) : null}
          <div className="divide-y divide-border">
            {data?.items.map((key) => (
              <div
                key={key.id}
                className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm"
              >
                <div>
                  <strong>{key.name}</strong>
                  {key.key_prefix && (
                    <>
                      {' '}
                      · <code>{key.key_prefix}…</code>
                    </>
                  )}
                  <p className="text-muted-foreground">
                    {key.expires_at
                      ? 'Expires ' + new Date(key.expires_at).toLocaleString()
                      : 'No expiry'}{' '}
                    ·{' '}
                    {key.last_used_at
                      ? 'Last used ' +
                        new Date(key.last_used_at).toLocaleString()
                      : 'Never used'}
                  </p>
                </div>
                {key.bootstrap ? (
                  <span className="text-muted-foreground">
                    Managed by deployment
                  </span>
                ) : (
                  <ConfirmDialog
                    destructive
                    title={'Revoke ' + key.name + '?'}
                    description="Services using this key will lose access immediately."
                    confirmLabel="Revoke"
                    trigger={
                      <Button size="sm" variant="outline" disabled={saving}>
                        Revoke
                      </Button>
                    }
                    onConfirm={() =>
                      save(() => platformRequest(path + '/' + key.id, 'DELETE'))
                    }
                  />
                )}
              </div>
            ))}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

type AuditEntry = {
  id: string;
  created_at: string;
  actor: string;
  action: string;
  tenant_id: string | null;
  resource_id: string | null;
  outcome: string;
  request_id: string;
};
const pageSize = 25;
export function AuditPanel() {
  const [query, setQuery] = useState('');
  const [offset, setOffset] = useState(0);
  const { data, error } = usePlatformData<{
    items: AuditEntry[];
    has_more: boolean;
  }>(
    'platform/audit-logs?limit=' + pageSize + '&offset=' + offset + '&' + query,
  );
  return (
    <div className="space-y-5">
      <header className="space-y-1">
        <h1 className="text-3xl font-semibold tracking-tight">Audit log</h1>
        <p className="text-sm text-muted-foreground">
          Platform changes and denied access, newest first. Times are local.
        </p>
      </header>
      <Card className="rounded-md border-border/70 shadow-sm shadow-black/5">
        <CardContent className="space-y-4">
          <form
            className="grid gap-3 text-sm sm:grid-cols-3"
            onSubmit={(e) => {
              e.preventDefault();
              const filters = new URLSearchParams();
              new FormData(e.currentTarget).forEach((value, key) => {
                if (value)
                  filters.set(
                    key,
                    key === 'since' || key === 'until'
                      ? new Date(String(value)).toISOString()
                      : String(value).trim(),
                  );
              });
              setOffset(0);
              setQuery(filters.toString());
            }}
          >
            <label>
              Tenant ID
              <Input name="tenant_id" />
            </label>
            <label>
              Actor
              <Input name="actor" />
            </label>
            <label>
              Action
              <Input name="action" />
            </label>
            <label>
              From
              <Input name="since" type="datetime-local" />
            </label>
            <label>
              Before
              <Input name="until" type="datetime-local" />
            </label>
            <div className="flex items-end gap-2">
              <Button>Filter</Button>
              <Button
                type="reset"
                variant="ghost"
                onClick={() => {
                  setOffset(0);
                  setQuery('');
                }}
              >
                Reset
              </Button>
            </div>
          </form>
          {!data ? (
            <p>{error || 'Loading events…'}</p>
          ) : !data.items.length ? (
            <p>No matching events.</p>
          ) : null}
          <div className="divide-y divide-border text-sm">
            {data?.items.map((row) => (
              <details key={row.id} className="break-all py-3">
                <summary className="cursor-pointer">
                  <strong>{row.action}</strong> · {row.outcome} ·{' '}
                  {row.tenant_id ?? 'Platform'}
                  <span className="block pl-4 text-muted-foreground">
                    {new Date(row.created_at).toLocaleString()} · {row.actor}
                  </span>
                </summary>
                <p className="mt-2 pl-4 text-xs">
                  Resource · {row.resource_id ?? '—'}
                  <br />
                  Request · {row.request_id}
                </p>
              </details>
            ))}
          </div>
          <div className="flex items-center justify-end gap-2 text-sm">
            <Button
              size="sm"
              variant="outline"
              disabled={!offset}
              onClick={() => setOffset(offset - pageSize)}
            >
              Previous
            </Button>
            Page {1 + offset / pageSize}
            <Button
              size="sm"
              variant="outline"
              disabled={!data?.has_more}
              onClick={() => setOffset(offset + pageSize)}
            >
              Next
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
