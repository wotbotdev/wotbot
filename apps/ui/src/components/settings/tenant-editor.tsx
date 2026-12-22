'use client';

import { useState, type FormEvent } from 'react';
import Link from 'next/link';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { toast } from 'sonner';
import { ArrowLeft, Settings, Users, ShieldCheck } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Switch } from '@/components/ui/switch';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Textarea } from '@/components/ui/textarea';
import { platformRequest, usePlatformData } from './platform-api';
import { TenantAuthentication, NewTenantProvider } from './authentication';
import { TenantAdmins } from './tenant-admins';
import {
  featureLabels,
  type Feature,
  type Tenant,
  type TenantData,
} from './tenant-types';

type EditorData = { tenant?: Tenant } & Pick<
  TenantData,
  'profiles' | 'unavailable'
>;

export function TenantEditor({ id }: { id?: string }) {
  const { data, error, refresh } = usePlatformData<EditorData>(
    id ? 'tenants?id=' + encodeURIComponent(id) : 'tenants',
  );
  if (error || (id && data && !data.tenant)) {
    return (
      <div className="space-y-4">
        <p role="alert">{error || 'Tenant not found'}</p>
        <Button asChild variant="outline">
          <Link href="/platform">
            <ArrowLeft />
            Tenants
          </Link>
        </Button>
        <Button variant="ghost" onClick={refresh}>
          Retry
        </Button>
      </div>
    );
  }
  if (!data) return <p role="status">Loading tenant settings…</p>;
  return <Editor key={id} {...data} refresh={refresh} />;
}

function Editor({
  tenant,
  profiles,
  unavailable,
  refresh,
}: EditorData & { refresh: () => void }) {
  const router = useRouter();
  const pathname = usePathname();
  const search = useSearchParams();
  const tab = search.get('tab');
  const currentTab =
    tenant && (tab === 'administrators' || tab === 'authentication')
      ? tab
      : 'settings';
  const showSettings = currentTab === 'settings';
  const [saving, setSaving] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const fields = new FormData(event.currentTarget);
    const features = Object.fromEntries(
      Object.keys(featureLabels).map((name) => [name, fields.has(name)]),
    );
    const branding = Object.fromEntries(
      ['app_name', 'logo_url', 'primary_color'].flatMap((key) =>
        fields.get(key) ? [[key, fields.get(key)]] : [],
      ),
    );
    const profile = fields.get('profile') || null;
    setSaving(true);
    try {
      await platformRequest(
        tenant ? 'tenants?id=' + tenant.id : 'tenants',
        tenant ? 'PATCH' : 'POST',
        {
          ...(!tenant && {
            id: fields.get('id'),
            oidc_provider: fields.get('oidc_provider') ?? undefined,
          }),
          ...(fields.get('admin') && {
            administrator: { email: fields.get('admin') },
          }),
          title: fields.get('title'),
          description: fields.get('description'),
          prompt_extra: fields.get('prompt_extra'),
          ...(profile !== tenant?.inference_profile && {
            inference_profile: profile,
          }),
          branding,
          features,
        },
      );
      toast.success(tenant ? 'Tenant saved' : 'Tenant created');
      router.replace('/platform');
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : 'Could not save tenant',
      );
      setSaving(false);
    }
  }

  const form = (
    <form id="tenant-settings" className="text-sm" onSubmit={submit}>
      <TenantFields
        tenant={tenant}
        profiles={profiles}
        unavailable={unavailable}
      />
    </form>
  );
  return (
    <div className="mx-auto -mt-4 max-w-7xl md:-mt-6">
      <header className="sticky -top-4 z-10 -mx-1 flex flex-wrap items-center justify-between gap-3 bg-background px-1 pb-3 pt-4 md:-top-6 md:pt-6">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="truncate text-2xl md:text-3xl font-semibold tracking-tight">
              {tenant?.title ?? 'New tenant'}
            </h1>
            {tenant && (
              <Badge
                variant={tenant.status === 'active' ? 'secondary' : 'outline'}
              >
                {tenant.status === 'active' ? 'Active' : 'Suspended'}
              </Badge>
            )}
          </div>
          <p className="break-words text-sm text-muted-foreground">
            {tenant
              ? tenant.id
              : 'Set up the workspace and its first administrator.'}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Button asChild variant="outline">
            <Link href="/platform">
              {showSettings ? 'Cancel' : 'All tenants'}
            </Link>
          </Button>
          {showSettings && (
            <Button type="submit" form="tenant-settings" disabled={saving}>
              {saving ? 'Saving…' : tenant ? 'Save changes' : 'Create tenant'}
            </Button>
          )}
        </div>
      </header>
      {tenant ? (
        <Tabs
          value={currentTab}
          onValueChange={(tab) =>
            router.replace(
              pathname + (tab === 'settings' ? '' : '?tab=' + tab),
              { scroll: false },
            )
          }
        >
          <TabsList
            variant="line"
            className="w-full flex-wrap border-b border-border [&_svg]:hidden sm:[&_svg]:inline [&_button]:px-2 [&_button]:text-xs sm:[&_button]:text-sm"
          >
            <TabsTrigger value="settings">
              <Settings />
              Settings
            </TabsTrigger>
            <TabsTrigger value="administrators">
              <Users />
              Administrators
            </TabsTrigger>
            <TabsTrigger value="authentication">
              <ShieldCheck />
              Authentication
            </TabsTrigger>
          </TabsList>
          <TabsContent
            value="settings"
            forceMount
            className="data-[state=inactive]:hidden"
          >
            {form}
          </TabsContent>
          <TabsContent value="administrators">
            <TenantAdmins tenant={tenant} />
          </TabsContent>
          <TabsContent value="authentication">
            <TenantAuthentication tenant={tenant} onSaved={refresh} />
          </TabsContent>
        </Tabs>
      ) : (
        form
      )}
    </div>
  );
}

function TenantFields({ tenant, profiles, unavailable }: EditorData) {
  return (
    <div className="grid items-start gap-5 lg:grid-cols-2">
      <div className="min-w-0 space-y-5">
        <Card>
          <CardHeader>
            <CardTitle>Tenant details</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <label className="space-y-1.5">
                Name
                <Input
                  name="title"
                  required
                  maxLength={255}
                  defaultValue={tenant?.title}
                />
              </label>
              <label className="space-y-1.5">
                Tenant ID
                <Input
                  name="id"
                  required
                  disabled={!!tenant}
                  defaultValue={tenant?.id}
                  pattern="[a-z0-9][a-z0-9_\-]{0,62}"
                  placeholder="example-team"
                  title="Use lowercase letters, digits, hyphens or underscores. Start with a letter or digit."
                />
              </label>
            </div>
            <label className="block space-y-1.5">
              Description
              <Textarea
                name="description"
                rows={2}
                maxLength={2000}
                defaultValue={tenant?.description}
              />
            </label>
            {!tenant && <NewTenantProvider />}
            {!tenant && (
              <label className="block space-y-1.5">
                First administrator email (optional)
                <Input
                  name="admin"
                  type="email"
                  autoComplete="off"
                  maxLength={320}
                />
              </label>
            )}
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Features</CardTitle>
            <CardDescription>
              User permissions still apply to enabled features.
            </CardDescription>
          </CardHeader>
          <CardContent className="divide-y divide-border">
            {(Object.keys(featureLabels) as Feature[]).map((name) => (
              <label
                key={name}
                className="flex cursor-pointer items-center justify-between gap-3 py-2 first:pt-0 last:pb-0"
              >
                <span>
                  {featureLabels[name]}
                  {/* The switch stays usable: a disabled one is missing from
                      the form data and would be saved as off. */}
                  {unavailable.includes(name) && (
                    <span className="block text-muted-foreground">
                      Not part of this deployment. The setting applies once it
                      is added.
                    </span>
                  )}
                </span>
                <Switch
                  name={name}
                  defaultChecked={tenant?.features[name] ?? true}
                />
              </label>
            ))}
          </CardContent>
        </Card>
      </div>
      <div className="min-w-0 space-y-5">
        <Card>
          <CardHeader>
            <CardTitle>Agent settings</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="space-y-1.5">
              <label className="block space-y-1.5">
                Inference profile
                <select
                  name="profile"
                  className="block h-9 w-full min-w-0 truncate rounded-lg border border-input bg-background px-2"
                  defaultValue={tenant?.inference_profile ?? ''}
                >
                  <option value="">Deployment default</option>
                  {tenant?.inference_profile &&
                    !profiles.some(
                      (p) => p.name === tenant.inference_profile,
                    ) && (
                      <option value={tenant.inference_profile}>
                        Unavailable · {tenant.inference_profile}
                      </option>
                    )}
                  {profiles.map((p) => (
                    <option key={p.name} value={p.name}>
                      {p.name} · {p.model} / {p.embedding_model}
                    </option>
                  ))}
                </select>
              </label>
              <p className="text-xs text-muted-foreground">
                Changing the embedding provider or model pauses semantic search
                while the index rebuilds.
              </p>
            </div>
            <label className="block space-y-1.5">
              Agent guidance
              <Textarea
                name="prompt_extra"
                maxLength={8000}
                rows={4}
                className="min-h-24"
                defaultValue={tenant?.prompt_extra}
              />
            </label>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>Branding</CardTitle>
            <CardDescription>
              Optional values for applications that use this tenant’s branding.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-[1fr_9rem]">
              <label className="space-y-1.5">
                Application name
                <Input
                  name="app_name"
                  maxLength={64}
                  defaultValue={tenant?.branding?.app_name}
                />
              </label>
              <label className="space-y-1.5">
                Primary color
                <Input
                  name="primary_color"
                  pattern="#[a-fA-F0-9]{6}"
                  title="Enter six hex digits after #."
                  placeholder="#2563eb"
                  defaultValue={tenant?.branding?.primary_color}
                />
              </label>
            </div>
            <label className="block space-y-1.5">
              Logo URL
              <Input
                name="logo_url"
                type="url"
                pattern="https://.+"
                title="Enter an HTTPS URL."
                placeholder="https://"
                defaultValue={tenant?.branding?.logo_url}
              />
            </label>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
