'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import { Pencil, Plus, Trash2, UsersRound, X } from 'lucide-react';
import { toast } from 'sonner';

import { ConfirmDialog } from '@/components/confirm-dialog';
import { useSession } from '@/components/session-provider';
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
import {
  createGroup,
  deleteGroup,
  fetchGroups,
  fetchUsers,
  personName,
  setGroupAdmin,
  setGroupMember,
  updateGroup,
  type TenantUser,
  type UserGroup,
} from '@/lib/people-api';

const SHOWN_MEMBERS = 3;

function errorMessage(err: unknown, fallback: string) {
  return err instanceof Error ? err.message : fallback;
}

function listMembers(names: string[]): string {
  if (names.length === 0) return 'Nobody yet';
  const shown = names.slice(0, SHOWN_MEMBERS).join(', ');
  const more = names.length - SHOWN_MEMBERS;
  return more > 0 ? `${shown} and ${more} more` : shown;
}

/** Groups of people in the current tenant, with whom admins share Things. */
export function GroupsPanel() {
  const [groups, setGroups] = useState<UserGroup[]>([]);
  const [users, setUsers] = useState<TenantUser[]>([]);
  const [loading, setLoading] = useState(true);
  // The group whose dialog is open; 'new' while creating one.
  const [openId, setOpenId] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [groupList, userList] = await Promise.all([
        fetchGroups(),
        fetchUsers(),
      ]);
      setGroups(groupList);
      setUsers(userList);
    } catch (err) {
      toast.error(errorMessage(err, 'Failed to load groups'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const usersById = useMemo(
    () => new Map(users.map((user) => [user.id, user])),
    [users],
  );
  const opened = groups.find((group) => group.id === openId) ?? null;

  return (
    <section className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <UsersRound className="size-5 text-muted-foreground" />
            <h3 className="text-lg font-medium">Groups</h3>
          </div>
          <p className="text-sm text-muted-foreground">
            Share a Thing with a group, and everyone in it can see it. Someone
            who leaves the group loses that access. A group&apos;s admins add,
            change and share the Things that belong to it.
          </p>
        </div>
        <Button onClick={() => setOpenId('new')}>
          <Plus className="mr-2 size-4" />
          New group
        </Button>
      </div>

      <Separator />

      {loading ? (
        <p className="text-sm text-muted-foreground">Loading...</p>
      ) : groups.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center py-12">
            <UsersRound className="mb-4 size-12 text-muted-foreground" />
            <p className="text-sm text-muted-foreground">
              No groups yet. Create one to share Things with several people at
              once.
            </p>
          </CardContent>
        </Card>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Group</TableHead>
              <TableHead>Members</TableHead>
              <TableHead className="w-24">
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {groups.map((group) => (
              <TableRow key={group.id}>
                <TableCell>
                  <div className="font-medium">{group.name}</div>
                  {group.login_group ? (
                    <div className="text-xs text-muted-foreground">
                      From login group {group.login_group}
                    </div>
                  ) : null}
                  {group.admins?.length ? (
                    <div className="whitespace-normal text-xs text-muted-foreground">
                      Admins:{' '}
                      {listMembers(
                        group.admins
                          .map((id) => personName(usersById.get(id), id))
                          .sort((a, b) => a.localeCompare(b)),
                      )}
                    </div>
                  ) : null}
                </TableCell>
                <TableCell className="whitespace-normal text-sm text-muted-foreground">
                  {listMembers(
                    group.members
                      .map((id) => personName(usersById.get(id), id))
                      .sort((a, b) => a.localeCompare(b)),
                  )}
                </TableCell>
                <TableCell className="text-right">
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label={`Edit ${group.name}`}
                    onClick={() => setOpenId(group.id)}
                  >
                    <Pencil className="size-4" />
                  </Button>
                  <ConfirmDialog
                    title={`Delete ${group.name}?`}
                    description="Its members stay in the tenant but lose access to the Things shared only with this group. The Things that belong to it stay, managed by the tenant's admins."
                    confirmLabel="Delete group"
                    destructive
                    trigger={
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Delete ${group.name}`}
                      >
                        <Trash2 className="size-4 text-destructive" />
                      </Button>
                    }
                    onConfirm={async () => {
                      try {
                        await deleteGroup(group.id);
                      } catch (err) {
                        toast.error(
                          errorMessage(err, 'Failed to delete the group'),
                        );
                      }
                      await load();
                    }}
                  />
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}

      {openId === 'new' ? (
        <NewGroupDialog
          onClose={() => setOpenId(null)}
          onCreated={async (group) => {
            await load();
            setOpenId(group.id);
          }}
        />
      ) : null}
      {opened ? (
        <GroupDialog
          key={opened.id}
          group={opened}
          users={users}
          onChanged={load}
          onClose={() => setOpenId(null)}
        />
      ) : null}
    </section>
  );
}

function NewGroupDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (group: UserGroup) => Promise<void>;
}) {
  const [name, setName] = useState('');
  const [saving, setSaving] = useState(false);

  async function create() {
    setSaving(true);
    try {
      await onCreated(await createGroup(name));
    } catch (err) {
      toast.error(errorMessage(err, 'Failed to create the group'));
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <form
          className="space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            void create();
          }}
        >
          <DialogHeader>
            <DialogTitle>New group</DialogTitle>
            <DialogDescription>
              You choose its members in the next step.
            </DialogDescription>
          </DialogHeader>
          <div>
            <label className="text-sm font-medium" htmlFor="group-name">
              Name
            </label>
            <Input
              id="group-name"
              autoFocus
              maxLength={128}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </div>
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="outline">
                Cancel
              </Button>
            </DialogClose>
            <Button type="submit" disabled={saving || !name.trim()}>
              {saving ? 'Creating…' : 'Create group'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Rename a group and change its members; each change is saved at once. */
function GroupDialog({
  group,
  users,
  onChanged,
  onClose,
}: {
  group: UserGroup;
  users: TenantUser[];
  onChanged: () => Promise<void>;
  onClose: () => void;
}) {
  const { login } = useSession();
  const [name, setName] = useState(group.name);
  const [saving, setSaving] = useState(false);
  const members = users.filter((user) => group.members.includes(user.id));
  const admins = new Set(group.admins ?? []);
  const others = users.filter((user) => !group.members.includes(user.id));

  async function change(action: () => Promise<unknown>, failure: string) {
    setSaving(true);
    try {
      await action();
      await onChanged();
    } catch (err) {
      toast.error(errorMessage(err, failure));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{group.name}</DialogTitle>
          <DialogDescription>
            Members see the Things shared with this group. Its admins also add,
            change and share the Things that belong to it, and keep their
            credentials. Changes apply at once.
          </DialogDescription>
        </DialogHeader>

        <form
          className="flex items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void change(
              () => updateGroup(group.id, { name }),
              'Failed to rename the group',
            );
          }}
        >
          <div className="flex-1">
            <label className="text-sm font-medium" htmlFor="group-name">
              Name
            </label>
            <Input
              id="group-name"
              maxLength={128}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </div>
          <Button
            type="submit"
            variant="outline"
            disabled={saving || !name.trim() || name.trim() === group.name}
          >
            Rename
          </Button>
        </form>

        {login !== 'none' || group.login_group ? (
          <LoginGroupField
            key={group.login_group}
            group={group}
            saving={saving}
            onSave={(login_group) =>
              void change(
                () => updateGroup(group.id, { login_group }),
                'Failed to change the login group',
              )
            }
          />
        ) : null}

        {group.login_group ? (
          <AdminLoginGroupField
            key={group.admin_login_group}
            group={group}
            saving={saving}
            onSave={(admin_login_group) =>
              void change(
                () => updateGroup(group.id, { admin_login_group }),
                'Failed to change the admin login group',
              )
            }
          />
        ) : null}

        <div className="space-y-2">
          <p className="text-sm font-medium">Members</p>
          {members.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              {group.login_group
                ? `Nobody yet. People in ${group.login_group} appear here once they sign in.`
                : 'Nobody yet.'}
            </p>
          ) : (
            <ul
              className="max-h-64 space-y-1 overflow-y-auto"
              aria-label={`Members of ${group.name}`}
            >
              {members.map((user) => (
                <li
                  key={user.id}
                  className="flex items-center justify-between gap-3"
                >
                  <div className="min-w-0">
                    <p className="truncate text-sm">
                      {personName(user, user.id)}
                    </p>
                    {user.display_name ? (
                      <p className="truncate text-xs text-muted-foreground">
                        {user.email}
                      </p>
                    ) : null}
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
                      <Switch
                        checked={admins.has(user.id)}
                        disabled={saving || Boolean(group.admin_login_group)}
                        aria-label={`${personName(user, user.id)} administers ${group.name}`}
                        onCheckedChange={(checked) =>
                          void change(
                            () => setGroupAdmin(group.id, user.id, checked),
                            'Failed to change the admins',
                          )
                        }
                      />
                      Admin
                    </label>
                    {group.login_group ? null : (
                      <Button
                        variant="ghost"
                        size="icon"
                        disabled={saving}
                        aria-label={`Remove ${personName(user, user.id)} from ${group.name}`}
                        onClick={() =>
                          void change(
                            () => setGroupMember(group.id, user.id, false),
                            'Failed to remove the member',
                          )
                        }
                      >
                        <X className="size-4" />
                      </Button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
          {others.length > 0 && !group.login_group ? (
            <Select
              value=""
              disabled={saving}
              onValueChange={(userId) =>
                void change(
                  () => setGroupMember(group.id, userId, true),
                  'Failed to add the member',
                )
              }
            >
              <SelectTrigger size="sm" aria-label="Add a member">
                <SelectValue placeholder="Add a member…" />
              </SelectTrigger>
              <SelectContent>
                {others.map((user) => (
                  <SelectItem key={user.id} value={user.id}>
                    {personName(user, user.id)}
                    {user.display_name ? ` · ${user.email}` : ''}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : null}
        </div>

        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline">Done</Button>
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Let a group of the sign-in provider decide who is in the group. */
function LoginGroupField({
  group,
  saving,
  onSave,
}: {
  group: UserGroup;
  saving: boolean;
  onSave: (loginGroup: string | null) => void;
}) {
  const [value, setValue] = useState(group.login_group ?? '');
  const [confirming, setConfirming] = useState(false);
  const wanted = value.trim();
  const count = group.members.length;

  return (
    <form
      className="space-y-1.5"
      onSubmit={(event) => {
        event.preventDefault();
        if (count > 0) setConfirming(true);
        else onSave(wanted);
      }}
    >
      <label className="text-sm font-medium" htmlFor="login-group">
        Login group
      </label>
      <div className="flex items-center gap-2">
        <Input
          id="login-group"
          className="flex-1"
          maxLength={512}
          placeholder="Such as /lakeside"
          autoCapitalize="none"
          spellCheck={false}
          value={value}
          onChange={(event) => setValue(event.target.value)}
        />
        <Button
          type="submit"
          variant="outline"
          disabled={saving || !wanted || wanted === group.login_group}
        >
          {group.login_group ? 'Change' : 'Link'}
        </Button>
        {group.login_group ? (
          <Button
            type="button"
            variant="outline"
            disabled={saving}
            onClick={() => onSave(null)}
          >
            Unlink
          </Button>
        ) : null}
      </div>
      <p className="text-xs text-muted-foreground">
        {group.login_group
          ? 'Your sign-in provider decides who is a member. The list is updated whenever someone signs in. Unlink it to change members by hand.'
          : 'Optional. Takes the members from a group of your sign-in provider. Enter its name exactly as the provider sends it.'}
      </p>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={`Take the members from ${wanted}?`}
        description={`The ${count === 1 ? 'current member is' : `${count} current members are`} removed and lose access to the Things shared with this group. Those who are in ${wanted} get it back at their next sign-in.`}
        confirmLabel="Link group"
        onConfirm={() => onSave(wanted)}
      />
    </form>
  );
}

/** Let a group of the sign-in provider decide who administers the group. */
function AdminLoginGroupField({
  group,
  saving,
  onSave,
}: {
  group: UserGroup;
  saving: boolean;
  onSave: (loginGroup: string | null) => void;
}) {
  const [value, setValue] = useState(group.admin_login_group ?? '');
  const [confirming, setConfirming] = useState(false);
  const wanted = value.trim();
  const count = group.admins?.length ?? 0;

  return (
    <form
      className="space-y-1.5"
      onSubmit={(event) => {
        event.preventDefault();
        if (count > 0 && !group.admin_login_group) setConfirming(true);
        else onSave(wanted);
      }}
    >
      <label className="text-sm font-medium" htmlFor="admin-login-group">
        Admin login group
      </label>
      <div className="flex items-center gap-2">
        <Input
          id="admin-login-group"
          className="flex-1"
          maxLength={512}
          placeholder="Such as /lakeside/admins"
          autoCapitalize="none"
          spellCheck={false}
          value={value}
          onChange={(event) => setValue(event.target.value)}
        />
        <Button
          type="submit"
          variant="outline"
          disabled={saving || !wanted || wanted === group.admin_login_group}
        >
          {group.admin_login_group ? 'Change' : 'Link'}
        </Button>
        {group.admin_login_group ? (
          <Button
            type="button"
            variant="outline"
            disabled={saving}
            onClick={() => onSave(null)}
          >
            Unlink
          </Button>
        ) : null}
      </div>
      <p className="text-xs text-muted-foreground">
        {group.admin_login_group
          ? 'Your sign-in provider decides who administers this group, at each sign-in. Its people are members too. Unlink it to choose admins by hand.'
          : 'Optional. Takes the admins from a group of your sign-in provider; they become members too. Without it, choose them among the members below.'}
      </p>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={`Take the admins from ${wanted}?`}
        description={`The ${count === 1 ? 'current admin stops' : `${count} current admins stop`} administering this group. Those who are in ${wanted} become admins at their next sign-in.`}
        confirmLabel="Link group"
        onConfirm={() => onSave(wanted)}
      />
    </form>
  );
}
