'use client';

import { useState } from 'react';
import { Copy, ExternalLink } from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  CardDescription,
} from '@/components/ui/card';
import { ConfirmDialog } from '@/components/confirm-dialog';
import { platformRequest, usePlatformData } from './platform-api';
import type { Tenant } from './tenant-types';

type Provider = {
  id: string;
  issuer: string;
  callback: string;
  platform: boolean;
  tenants: string[];
};
type Providers = { enabled: boolean; items: Provider[] };
const endpoint = 'platform/auth-providers';

function ProviderDetails({ provider }: { provider: Provider }) {
  const [status, setStatus] = useState('');
  const path = endpoint + '/' + provider.id + '/test';
  async function test() {
    setStatus('Checking…');
    try {
      await platformRequest(path, 'POST');
      setStatus('Discovery and signing keys verified');
    } catch (error) {
      setStatus(error instanceof Error ? error.message : 'Connection failed');
    }
  }
  return (
    <div className="space-y-4 text-sm">
      <dl className="space-y-2 break-all">
        <div>
          <dt className="text-muted-foreground">Issuer</dt>
          <dd>{provider.issuer}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Callback URL</dt>
          <dd>{provider.callback}</dd>
        </div>
      </dl>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          onClick={test}
          disabled={status === 'Checking…'}
        >
          Test connection
        </Button>
        <form
          action={'/api/admin/' + path + '?interactive=true'}
          method="post"
          target="_blank"
          rel="noopener"
        >
          <Button variant="outline" type="submit">
            <ExternalLink />
            Test sign-in
          </Button>
        </form>
      </div>
      <p role="status" className="text-muted-foreground">
        {status || 'Connection not tested'}
      </p>
    </div>
  );
}

export function ProvidersPanel() {
  const { data, error } = usePlatformData<Providers>(endpoint);
  return (
    <div className="space-y-5">
      <header className="space-y-1">
        <h1 className="text-3xl font-semibold tracking-tight">
          Authentication providers
        </h1>
        <p className="text-sm text-muted-foreground">
          Operators configure OpenID Connect providers at deployment. Assign one
          in each tenant’s Authentication tab.
        </p>
      </header>
      {!data ? (
        <p>{error || 'Loading providers…'}</p>
      ) : !data.enabled ? (
        <p>Sign-in is off for this development deployment.</p>
      ) : null}
      <div className="grid gap-4 lg:grid-cols-2">
        {data?.items.map((provider) => (
          <Card key={provider.id} className="min-w-0">
            <CardHeader>
              <CardTitle className="break-all">{provider.id}</CardTitle>
              <CardDescription className="break-words">
                {provider.platform && 'Platform administration · '}
                {provider.tenants.length
                  ? 'Tenants · ' + provider.tenants.join(', ')
                  : 'No tenants assigned'}
              </CardDescription>
            </CardHeader>
            <CardContent>
              <ProviderDetails provider={provider} />
            </CardContent>
          </Card>
        ))}
      </div>
    </div>
  );
}

function Selector({
  items,
  value,
  onChange,
}: {
  items: Provider[];
  value?: string;
  onChange?: (value: string) => void;
}) {
  return (
    <label className="block space-y-1.5 text-sm">
      Authentication provider
      <select
        name="oidc_provider"
        className="block h-9 w-full rounded-md border bg-background px-2"
        required
        value={value}
        defaultValue={value === undefined ? '' : undefined}
        onChange={(event) => onChange?.(event.target.value)}
      >
        <option value="" disabled>
          Choose an OIDC provider
        </option>
        {items.map((item) => (
          <option key={item.id} value={item.id}>
            {item.id}
          </option>
        ))}
      </select>
    </label>
  );
}

export function NewTenantProvider() {
  const { data, error } = usePlatformData<Providers>(endpoint);
  if (!data)
    return <p role="status">{error || 'Loading authentication providers…'}</p>;
  return data.enabled ? <Selector items={data.items} /> : null;
}

export function TenantAuthentication({
  tenant,
  onSaved,
}: {
  tenant: Tenant;
  onSaved: () => void;
}) {
  const { data, error, save, saving } = usePlatformData<Providers>(endpoint);
  const [selected, setSelected] = useState(tenant.oidc_provider ?? '');
  if (!data) return <p>{error || 'Loading authentication providers…'}</p>;
  if (!data.enabled)
    return <p>Sign-in is off for this development deployment.</p>;
  const current = data.items.find((p) => p.id === tenant.oidc_provider);
  const chosen = data.items.find((p) => p.id === selected);
  const direct = '/t/' + tenant.id + '/login';
  const login = tenant.login_url ?? direct;
  return (
    <div className="grid items-start gap-5 lg:grid-cols-2">
      <Card className="min-w-0">
        <CardHeader>
          <CardTitle>Tenant sign-in</CardTitle>
          <CardDescription className="break-words">
            {current
              ? 'Assigned provider · ' + current.id
              : tenant.oidc_provider
                ? 'Provider unavailable · ' + tenant.oidc_provider
                : 'Assign a provider to enable sign-in.'}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <Selector
            items={data.items}
            value={chosen?.id ?? ''}
            onChange={setSelected}
          />
          <ConfirmDialog
            title="Change authentication provider?"
            description="This ends all tenant sessions. Existing users need an identity reset before signing in through a different provider. Start with a tenant administrator."
            confirmLabel="Assign provider"
            trigger={
              <Button disabled={!chosen || chosen.id === current?.id || saving}>
                Assign provider
              </Button>
            }
            onConfirm={() =>
              save(async () => {
                await platformRequest('tenants?id=' + tenant.id, 'PATCH', {
                  oidc_provider: selected,
                });
                toast.success('Provider assigned');
                onSaved();
              })
            }
          />
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <code className="break-all">{login}</code>
            {tenant.login_url && (
              <span className="basis-full text-muted-foreground">
                Central login <code>{direct}</code>
              </span>
            )}
            <Button
              variant="outline"
              size="sm"
              onClick={async () => {
                try {
                  await navigator.clipboard.writeText(
                    new URL(login, window.location.origin).href,
                  );
                  toast.success('Login URL copied');
                } catch {
                  toast.error('Could not copy the login URL');
                }
              }}
            >
              <Copy />
              Copy login URL
            </Button>
          </div>
        </CardContent>
      </Card>
      {chosen && (
        <Card className="min-w-0">
          <CardHeader>
            <CardTitle className="break-all">{chosen.id}</CardTitle>
            <CardDescription>
              Test sign-in opens the provider in a new tab and preserves your
              platform session.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <ProviderDetails key={chosen.id} provider={chosen} />
          </CardContent>
        </Card>
      )}
    </div>
  );
}
