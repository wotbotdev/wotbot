'use client';

import { useState, type FormEvent } from 'react';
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
import { Input } from '@/components/ui/input';
import { platformRequest, usePlatformData } from './platform-api';
import type { JoinRule, Tenant } from './tenant-types';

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
      const { missing_scopes: missing } = await platformRequest<{
        missing_scopes: string[];
      }>(path, 'POST');
      setStatus(
        missing.length === 0
          ? 'Discovery and signing keys verified'
          : `Discovery and signing keys verified, but the provider does not offer the ${missing.length === 1 ? 'scope' : 'scopes'} ${missing.join(', ')}. It may refuse every sign-in until it does, or until the provider's "scopes" setting leaves ${missing.length === 1 ? 'it' : 'them'} out.`,
      );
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
      <JoiningCard tenant={tenant} />
      {chosen && (
        <Card className="min-w-0">
          <CardHeader>
            <CardTitle className="break-all">{chosen.id}</CardTitle>
            <CardDescription>
              Test sign-in opens the provider in a new tab and shows the groups
              and claims it sends. Your platform session stays.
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

type JoinMode = 'invited' | 'group' | 'claim';

function joinMode(rule: JoinRule | null): JoinMode {
  if (!rule) return 'invited';
  return 'group' in rule ? 'group' : 'claim';
}

/** Who gets an account at their first sign-in, besides invited people. */
function JoiningCard({ tenant }: { tenant: Tenant }) {
  const [saved, setSaved] = useState<JoinRule | null>(tenant.join_rule ?? null);
  const [mode, setMode] = useState<JoinMode>(joinMode(saved));
  const [group, setGroup] = useState(
    saved && 'group' in saved ? saved.group : '',
  );
  const [claim, setClaim] = useState(
    saved && 'claim' in saved ? saved.claim : '',
  );
  const [value, setValue] = useState(
    saved && 'claim' in saved ? saved.value : '',
  );
  const [saving, setSaving] = useState(false);

  const rule: JoinRule | null =
    mode === 'group'
      ? { group: group.trim() }
      : mode === 'claim'
        ? { claim: claim.trim(), value: value.trim() }
        : null;
  const complete = rule === null || Object.values(rule).every(Boolean);
  const changed = JSON.stringify(rule) !== JSON.stringify(saved);

  async function save(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    try {
      const updated = await platformRequest<Tenant>(
        'tenants?id=' + tenant.id,
        'PATCH',
        { join_rule: rule },
      );
      setSaved(updated.join_rule);
      toast.success('Joining saved');
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : 'Could not save joining',
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card className="min-w-0">
      <CardHeader>
        <CardTitle>Who can join</CardTitle>
        <CardDescription>
          Invited people can always sign in. You can also let people in by what
          the provider says about them.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form className="space-y-4 text-sm" onSubmit={save}>
          <label className="block space-y-1.5">
            New accounts
            <select
              className="block h-9 w-full rounded-md border bg-background px-2"
              value={mode}
              onChange={(event) => setMode(event.target.value as JoinMode)}
            >
              <option value="invited">Only for invited people</option>
              <option value="group">For everyone in a login group</option>
              <option value="claim">For everyone with a certain claim</option>
            </select>
          </label>
          {mode === 'group' && (
            <label className="block space-y-1.5">
              Login group
              <Input
                required
                maxLength={512}
                placeholder="/region"
                value={group}
                onChange={(event) => setGroup(event.target.value)}
              />
            </label>
          )}
          {mode === 'claim' && (
            <div className="grid gap-4 sm:grid-cols-2">
              <label className="block space-y-1.5">
                Claim
                <Input
                  required
                  maxLength={512}
                  placeholder="tenant_id"
                  value={claim}
                  onChange={(event) => setClaim(event.target.value)}
                />
              </label>
              <label className="block space-y-1.5">
                Value
                <Input
                  required
                  maxLength={512}
                  value={value}
                  onChange={(event) => setValue(event.target.value)}
                />
              </label>
            </div>
          )}
          <p className="text-muted-foreground">
            {mode === 'invited'
              ? 'People who already joined by themselves keep their accounts until a tenant administrator removes them.'
              : 'They need a verified email address and join as members. Whoever no longer matches cannot sign in any more. Write the group or claim exactly as Test sign-in shows it.'}
          </p>
          <Button type="submit" disabled={!changed || !complete || saving}>
            {saving ? 'Saving…' : 'Save'}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
