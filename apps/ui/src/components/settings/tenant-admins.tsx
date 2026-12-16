'use client';
import { useState } from 'react';
import { ConfirmDialog } from '@/components/confirm-dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Card,
  CardHeader,
  CardTitle,
  CardDescription,
  CardContent,
} from '@/components/ui/card';
import { platformRequest, usePlatformData } from './platform-api';

type Admin = {
  id: string;
  email: string;
  display_name: string;
  is_active: boolean;
  signed_in: boolean;
};
export function TenantAdmins({
  tenant,
}: {
  tenant: { id: string; title: string };
}) {
  const path = 'tenants/' + tenant.id + '/admins';
  const { data, error, save, saving } = usePlatformData<{ items: Admin[] }>(
    path,
  );
  const [editing, setEditing] = useState<Admin>();
  return (
    <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1.7fr)_minmax(18rem,1fr)]">
      <Card>
        <CardHeader>
          <CardTitle>Tenant administrators</CardTitle>
          <CardDescription>
            Administrators manage users and integrations in {tenant.title}.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {error ? (
            <p role="alert">{error}</p>
          ) : !data ? (
            <p>Loading administrators…</p>
          ) : !data.items.length ? (
            <p className="text-sm text-muted-foreground">
              No administrators yet.
            </p>
          ) : null}
          <div className="divide-y divide-border">
            {data?.items.map((admin) => (
              <div
                key={admin.id}
                className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm"
              >
                <div className="min-w-0 break-all">
                  <strong>{admin.display_name || admin.email}</strong>
                  <p className="text-muted-foreground">
                    {admin.display_name && admin.email + ' · '}
                    {!admin.is_active
                      ? 'Disabled'
                      : admin.signed_in
                        ? 'Active'
                        : 'Invited'}
                  </p>
                </div>
                <div className="flex flex-wrap gap-1">
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={saving}
                    onClick={() => setEditing(admin)}
                  >
                    Edit
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={saving}
                    onClick={() =>
                      void save(() =>
                        platformRequest(path + '/' + admin.id, 'PATCH', {
                          is_active: !admin.is_active,
                        }),
                      )
                    }
                  >
                    {admin.is_active ? 'Disable' : 'Enable'}
                  </Button>
                  {admin.signed_in && (
                    <ConfirmDialog
                      title={'Reset identity for ' + admin.email + '?'}
                      description="This signs the administrator out. The next verified sign-in with this address will bind a new identity and retain all access."
                      confirmLabel="Reset identity"
                      trigger={
                        <Button size="sm" variant="outline" disabled={saving}>
                          Reset identity
                        </Button>
                      }
                      onConfirm={() =>
                        save(() =>
                          platformRequest(
                            path + '/' + admin.id + '/reset-identity',
                            'POST',
                          ),
                        )
                      }
                    />
                  )}
                  <ConfirmDialog
                    destructive
                    title={'Remove ' + admin.email + '?'}
                    description="This deletes the tenant account and ends its sessions."
                    confirmLabel="Remove"
                    trigger={
                      <Button size="sm" variant="ghost" disabled={saving}>
                        Remove
                      </Button>
                    }
                    onConfirm={() =>
                      save(async () => {
                        await platformRequest(path + '/' + admin.id, 'DELETE');
                        if (editing?.id === admin.id) setEditing(undefined);
                      })
                    }
                  />
                </div>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>
            {editing ? 'Edit administrator' : 'Invite administrator'}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <form
            className="space-y-4"
            key={editing?.id || 'invite'}
            onSubmit={(event) => {
              event.preventDefault();
              const form = event.currentTarget;
              const fields = new FormData(form);
              void save(async () => {
                const display_name = fields.get('name');
                if (editing)
                  await platformRequest(path + '/' + editing.id, 'PATCH', {
                    display_name,
                  });
                else
                  await platformRequest(path, 'POST', {
                    email: fields.get('email'),
                    display_name,
                  });
                form.reset();
                setEditing(undefined);
              });
            }}
          >
            <label className="block text-sm">
              Email
              <Input
                required
                type="email"
                name="email"
                disabled={!!editing}
                defaultValue={editing?.email}
              />
            </label>
            <label className="block text-sm">
              Display name
              <Input
                name="name"
                autoFocus={!!editing}
                maxLength={128}
                defaultValue={editing?.display_name}
              />
            </label>
            <div className="flex justify-end gap-2">
              {editing && (
                <Button
                  variant="outline"
                  type="button"
                  onClick={() => setEditing(undefined)}
                >
                  Cancel
                </Button>
              )}
              <Button disabled={saving}>
                {editing ? 'Save changes' : 'Invite administrator'}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
