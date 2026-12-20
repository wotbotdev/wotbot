'use client';

import { useCallback, useEffect, useState } from 'react';
import { Plus, Trash2, Users } from 'lucide-react';
import { toast } from 'sonner';

import { ConfirmDialog } from '@/components/confirm-dialog';
import { useSession } from '@/components/session-provider';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Separator } from '@/components/ui/separator';
import { Switch } from '@/components/ui/switch';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { httpClient, httpJson } from '@/lib/http-client';
import {
  fetchGroups,
  fetchUsers,
  type TenantUser,
  type UserGroup,
} from '@/lib/people-api';
import { pauseNotice } from '@/lib/pausing';

const ASSIGNABLE_ROLES = [
  {
    value: 'member',
    label: 'Member',
    hint: 'Chat with the agent; browse Things, jobs and panels',
  },
  {
    value: 'admin',
    label: 'Tenant admin',
    hint: 'Everything in this tenant, including users and keys',
  },
] as const;

function formatDate(iso: string | null): string {
  if (!iso) return 'Never';
  return new Date(iso).toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function errorMessage(err: unknown, fallback: string) {
  return err instanceof Error ? err.message : fallback;
}

/**
 * The people of the current tenant. They sign in through the configured
 * sign-in provider; an invitation (their email address) is what lets them in.
 */
export function UsersPanel() {
  const { user: me, login } = useSession();
  const [users, setUsers] = useState<TenantUser[]>([]);
  const [groups, setGroups] = useState<UserGroup[]>([]);
  const [loading, setLoading] = useState(true);
  const [inviteOpen, setInviteOpen] = useState(false);
  const [removeTarget, setRemoveTarget] = useState<TenantUser | null>(null);
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [role, setRole] = useState<string>('member');
  const [saving, setSaving] = useState(false);

  const loadUsers = useCallback(async () => {
    try {
      const [userList, groupList] = await Promise.all([
        fetchUsers(),
        fetchGroups(),
      ]);
      setUsers(userList);
      setGroups(groupList);
    } catch (err) {
      toast.error(errorMessage(err, 'Failed to load users'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadUsers();
  }, [loadUsers]);

  async function invite() {
    setSaving(true);
    try {
      await httpJson('/users', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email: email.trim(),
          display_name: displayName.trim(),
          role,
        }),
      });
      setInviteOpen(false);
      setEmail('');
      setDisplayName('');
      setRole('member');
      toast.success('Invitation saved. They can sign in now.');
      await loadUsers();
    } catch (err) {
      toast.error(errorMessage(err, 'Failed to invite the user'));
    } finally {
      setSaving(false);
    }
  }

  async function update(target: TenantUser, change: Partial<TenantUser>) {
    try {
      await httpJson(`/users/${encodeURIComponent(target.id)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(change),
      });
      await loadUsers();
    } catch (err) {
      toast.error(errorMessage(err, 'Failed to update the user'));
    }
  }

  async function remove(target: TenantUser) {
    try {
      await httpClient(`/users/${encodeURIComponent(target.id)}`, {
        method: 'DELETE',
      });
      setRemoveTarget(null);
      await loadUsers();
    } catch (err) {
      toast.error(errorMessage(err, 'Failed to remove the user'));
    }
  }

  return (
    <div className="space-y-8">
      <section className="space-y-4">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <Users className="size-5 text-muted-foreground" />
              <h3 className="text-lg font-medium">Users</h3>
            </div>
            <p className="text-sm text-muted-foreground">
              Invite people by the email address they sign in with. Their role
              decides what they can do in this tenant.
            </p>
          </div>
          <Button onClick={() => setInviteOpen(true)}>
            <Plus className="mr-2 size-4" />
            Invite user
          </Button>
        </div>

        {login === 'none' && (
          <p className="text-sm text-muted-foreground">
            Sign-in is off for this WoTBot, so invited users cannot sign in yet.
            Configure OIDC and assign a provider before inviting people to sign
            in.
          </p>
        )}

        <Separator />

        {loading ? (
          <p className="text-sm text-muted-foreground">Loading...</p>
        ) : users.length === 0 ? (
          <Card>
            <CardContent className="flex flex-col items-center justify-center py-12">
              <Users className="mb-4 size-12 text-muted-foreground" />
              <p className="text-sm text-muted-foreground">
                No users yet. Invite someone to get started.
              </p>
            </CardContent>
          </Card>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>User</TableHead>
                <TableHead>Role</TableHead>
                <TableHead>Last sign-in</TableHead>
                <TableHead>Active</TableHead>
                <TableHead className="w-12">
                  <span className="sr-only">Remove</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {users.map((account) => {
                const isSelf = account.id === me?.user_id;
                const paused = pauseNotice(account);
                const groupNames = groups
                  .filter((group) => group.members.includes(account.id))
                  .map((group) => group.name);
                return (
                  <TableRow key={account.id}>
                    <TableCell>
                      <div className="font-medium">
                        {account.display_name || account.email}
                        {isSelf && (
                          <span className="ml-2 text-xs text-muted-foreground">
                            (you)
                          </span>
                        )}
                      </div>
                      {account.display_name && (
                        <div className="text-xs text-muted-foreground">
                          {account.email}
                        </div>
                      )}
                      <div className="whitespace-normal text-xs text-muted-foreground">
                        {[
                          groupNames.length > 0 &&
                            `In ${groupNames.join(', ')}`,
                          account.joined_automatically &&
                            'Joined by signing in',
                        ]
                          .filter(Boolean)
                          .join(' · ')}
                      </div>
                      {paused && (
                        <div className="whitespace-normal text-xs text-amber-600 dark:text-amber-400">
                          API keys and jobs {paused}
                        </div>
                      )}
                    </TableCell>
                    <TableCell>
                      <Select
                        value={account.role}
                        disabled={isSelf}
                        onValueChange={(value) =>
                          void update(account, {
                            role: value as TenantUser['role'],
                          })
                        }
                      >
                        <SelectTrigger
                          size="sm"
                          className="w-36"
                          aria-label={`Role of ${account.email}`}
                        >
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {ASSIGNABLE_ROLES.map((option) => (
                            <SelectItem key={option.value} value={option.value}>
                              {option.label}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </TableCell>
                    <TableCell className="text-sm text-muted-foreground">
                      {account.signed_in ? (
                        formatDate(account.last_login_at)
                      ) : (
                        <Badge variant="outline">Invited</Badge>
                      )}
                    </TableCell>
                    <TableCell>
                      <Switch
                        checked={account.is_active}
                        disabled={isSelf}
                        aria-label={`${account.email} is active`}
                        onCheckedChange={(checked) =>
                          void update(account, { is_active: checked })
                        }
                      />
                    </TableCell>
                    <TableCell>
                      {account.role === 'member' &&
                        account.signed_in &&
                        !isSelf && (
                          <ConfirmDialog
                            title={'Reset identity for ' + account.email + '?'}
                            description="This ends existing sessions and lets the next verified sign-in with this address claim this account."
                            confirmLabel="Reset identity"
                            trigger={
                              <Button size="sm" variant="outline">
                                Reset identity
                              </Button>
                            }
                            onConfirm={async () => {
                              try {
                                await httpClient(
                                  '/users/' + account.id + '/reset-identity',
                                  { method: 'POST' },
                                );
                                await loadUsers();
                                toast.success('Identity reset');
                              } catch (err) {
                                toast.error(
                                  errorMessage(err, 'Unable to reset identity'),
                                );
                              }
                            }}
                          />
                        )}
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        disabled={isSelf}
                        aria-label={`Remove ${account.email}`}
                        onClick={() => setRemoveTarget(account)}
                      >
                        <Trash2 className="size-4 text-destructive" />
                      </Button>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        )}
      </section>

      <Dialog open={inviteOpen} onOpenChange={setInviteOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Invite user</DialogTitle>
            <DialogDescription>
              They can sign in once the sign-in provider confirms this email
              address.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-2">
            <div>
              <label className="text-sm font-medium" htmlFor="user-email">
                Email
              </label>
              <Input
                id="user-email"
                type="email"
                placeholder="name@example.org"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </div>
            <div>
              <label className="text-sm font-medium" htmlFor="user-name">
                Name (optional)
              </label>
              <Input
                id="user-name"
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
              />
            </div>
            <div>
              <label className="text-sm font-medium" htmlFor="user-role">
                Role
              </label>
              <Select value={role} onValueChange={setRole}>
                <SelectTrigger id="user-role" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {ASSIGNABLE_ROLES.map((option) => (
                    <SelectItem key={option.value} value={option.value}>
                      {option.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="mt-1 text-xs text-muted-foreground">
                {ASSIGNABLE_ROLES.find((option) => option.value === role)?.hint}
              </p>
            </div>
          </div>
          <DialogFooter>
            <DialogClose asChild>
              <Button variant="outline">Cancel</Button>
            </DialogClose>
            <Button
              onClick={() => void invite()}
              disabled={saving || !email.includes('@')}
            >
              {saving ? 'Inviting...' : 'Invite'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={removeTarget !== null}
        onOpenChange={(open) => {
          if (!open) setRemoveTarget(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Remove user</DialogTitle>
            <DialogDescription>
              Remove &quot;{removeTarget?.email}&quot;? They are signed out and
              their API keys stop working. Their chats stay in the tenant
              without an owner.
              {removeTarget?.joined_automatically &&
                ' They joined by signing in and may get a new account the same way. To keep them out, turn off Active instead.'}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRemoveTarget(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              onClick={() => removeTarget && void remove(removeTarget)}
            >
              Remove
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
