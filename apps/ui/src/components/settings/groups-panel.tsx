'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import { Pencil, Plus, Trash2, UsersRound, X } from 'lucide-react';
import { toast } from 'sonner';

import { ConfirmDialog } from '@/components/confirm-dialog';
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
  renameGroup,
  setGroupMember,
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
            who leaves the group loses that access.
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
                <TableCell className="font-medium">{group.name}</TableCell>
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
                    description="Its members stay in the tenant but lose access to the Things shared only with this group."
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
              You add its members in the next step.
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
  const [name, setName] = useState(group.name);
  const [saving, setSaving] = useState(false);
  const members = users.filter((user) => group.members.includes(user.id));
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
            Members see the Things shared with this group. Changes apply at
            once.
          </DialogDescription>
        </DialogHeader>

        <form
          className="flex items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void change(
              () => renameGroup(group.id, name),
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

        <div className="space-y-2">
          <p className="text-sm font-medium">Members</p>
          {members.length === 0 ? (
            <p className="text-sm text-muted-foreground">Nobody yet.</p>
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
                </li>
              ))}
            </ul>
          )}
          {others.length > 0 ? (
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
