'use client';

import { useEffect, useMemo, useState } from 'react';
import { Share2, X } from 'lucide-react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import {
  fetchGroups,
  fetchUsers,
  personName,
  type TenantUser,
  type UserGroup,
} from '@/lib/people-api';
import {
  fetchThingShares,
  isForEveryone,
  saveThingShares,
  type ShareLevel,
} from '@/lib/things-api';

const NOT_SHARED = 'none';

const LEVELS: { value: ShareLevel; label: string }[] = [
  { value: 'view', label: 'Can view' },
  { value: 'use', label: 'Can use' },
];

interface Grantee {
  id: string;
  name: string;
  hint?: string;
}

type Levels = Map<string, ShareLevel>;

function withLevel(
  levels: Levels,
  id: string,
  level: ShareLevel | null,
): Levels {
  const next = new Map(levels);
  if (level) next.set(id, level);
  else next.delete(id);
  return next;
}

/** The groups, or the people, with a share of their own. */
function GranteeSection({
  title,
  empty,
  addLabel,
  listLabel,
  levels,
  describe,
  addable,
  onChange,
}: {
  title: string;
  empty: string;
  addLabel: string;
  listLabel: string;
  levels: Levels;
  describe: (id: string) => Grantee;
  addable: Grantee[];
  onChange: (id: string, level: ShareLevel | null) => void;
}) {
  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">{title}</p>
      {levels.size === 0 ? (
        <p className="text-sm text-muted-foreground">{empty}</p>
      ) : (
        <ul className="space-y-2" aria-label={listLabel}>
          {[...levels].map(([id, level]) => {
            const { name, hint } = describe(id);
            return (
              <li key={id} className="flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <p className="truncate text-sm">{name}</p>
                  {hint ? (
                    <p className="truncate text-xs text-muted-foreground">
                      {hint}
                    </p>
                  ) : null}
                </div>
                <div className="flex items-center gap-1">
                  <Select
                    value={level}
                    onValueChange={(value) => onChange(id, value as ShareLevel)}
                  >
                    <SelectTrigger
                      size="sm"
                      className="w-36"
                      aria-label={`Access for ${name}`}
                    >
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {LEVELS.map((option) => (
                        <SelectItem key={option.value} value={option.value}>
                          {option.label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <Button
                    size="icon"
                    variant="ghost"
                    aria-label={`Stop sharing with ${name}`}
                    onClick={() => onChange(id, null)}
                  >
                    <X className="h-4 w-4" />
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {addable.length > 0 ? (
        <Select value="" onValueChange={(id) => onChange(id, 'view')}>
          <SelectTrigger size="sm" aria-label={addLabel}>
            <SelectValue placeholder={`${addLabel}…`} />
          </SelectTrigger>
          <SelectContent>
            {addable.map(({ id, name, hint }) => (
              <SelectItem key={id} value={id}>
                {name}
                {hint ? ` · ${hint}` : ''}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : null}
    </div>
  );
}

function describeGroup(group: UserGroup | undefined, id: string): Grantee {
  if (!group) return { id, name: id };
  const count = group.members.length;
  return {
    id,
    name: group.name,
    hint: `${count} ${count === 1 ? 'member' : 'members'}`,
  };
}

function describePerson(user: TenantUser | undefined, id: string): Grantee {
  return {
    id,
    name: personName(user, id),
    hint: user?.display_name ? user.email : undefined,
  };
}

/**
 * Who besides the tenant's admins may see a Thing, and whether they may also
 * operate it. Saving replaces all of the Thing's shares.
 */
export function ThingShareDialog({
  thingId,
  thingTitle,
  onSaved,
}: {
  thingId: string;
  thingTitle: string;
  onSaved?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [users, setUsers] = useState<TenantUser[]>([]);
  const [everyone, setEveryone] = useState<ShareLevel | null>(null);
  const [groups, setGroups] = useState<UserGroup[]>([]);
  const [groupLevels, setGroupLevels] = useState<Levels>(new Map());
  const [people, setPeople] = useState<Levels>(new Map());
  const [isLoading, setIsLoading] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setIsLoading(true);
    setLoadError(null);
    Promise.all([fetchThingShares(thingId), fetchUsers(), fetchGroups()])
      .then(([shares, userList, groupList]) => {
        if (cancelled) return;
        setUsers(userList);
        setGroups(groupList);
        setEveryone(shares.find(isForEveryone)?.level ?? null);
        setGroupLevels(
          new Map(
            shares.flatMap((s) => (s.group_id ? [[s.group_id, s.level]] : [])),
          ),
        );
        setPeople(
          new Map(
            shares.flatMap((s) => (s.user_id ? [[s.user_id, s.level]] : [])),
          ),
        );
      })
      .catch((error) => {
        if (!cancelled) {
          setLoadError(
            error instanceof Error ? error.message : 'Could not load shares',
          );
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, thingId]);

  const usersById = useMemo(
    () => new Map(users.map((user) => [user.id, user])),
    [users],
  );
  const groupsById = useMemo(
    () => new Map(groups.map((group) => [group.id, group])),
    [groups],
  );

  // Admins already see and operate every Thing; sharing is for members.
  const addablePeople = useMemo(
    () =>
      users
        .filter(
          (user) =>
            user.role === 'member' && user.is_active && !people.has(user.id),
        )
        .map((user) => describePerson(user, user.id)),
    [people, users],
  );
  const addableGroups = useMemo(
    () =>
      groups
        .filter((group) => !groupLevels.has(group.id))
        .map((group) => describeGroup(group, group.id)),
    [groupLevels, groups],
  );

  async function save() {
    setIsSaving(true);
    try {
      await saveThingShares(thingId, [
        ...(everyone
          ? [{ user_id: null, group_id: null, level: everyone }]
          : []),
        ...[...groupLevels].map(([group_id, level]) => ({
          user_id: null,
          group_id,
          level,
        })),
        ...[...people].map(([user_id, level]) => ({
          user_id,
          group_id: null,
          level,
        })),
      ]);
      toast.success(`Sharing of ${thingTitle} saved`);
      setOpen(false);
      onSaved?.();
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : 'Could not save sharing',
      );
    } finally {
      setIsSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline">
          <Share2 className="h-4 w-4" />
          Share
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Share {thingTitle}</DialogTitle>
          <DialogDescription>
            Admins see and operate every Thing. Members see a Thing only once it
            is shared with them, one of their groups or everyone.
          </DialogDescription>
        </DialogHeader>

        {isLoading ? (
          <div className="space-y-2">
            <Skeleton className="h-10 w-full" />
            <Skeleton className="h-10 w-full" />
          </div>
        ) : loadError ? (
          <p className="text-sm text-destructive">{loadError}</p>
        ) : (
          <div className="space-y-5">
            <div className="flex items-center justify-between gap-3">
              <div>
                <p className="text-sm font-medium">Everyone in this tenant</p>
                <p className="text-xs text-muted-foreground">
                  Including people invited later
                </p>
              </div>
              <Select
                value={everyone ?? NOT_SHARED}
                onValueChange={(value) =>
                  setEveryone(
                    value === NOT_SHARED ? null : (value as ShareLevel),
                  )
                }
              >
                <SelectTrigger
                  size="sm"
                  className="w-36"
                  aria-label="Access for everyone in this tenant"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={NOT_SHARED}>Not shared</SelectItem>
                  {LEVELS.map((level) => (
                    <SelectItem key={level.value} value={level.value}>
                      {level.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <GranteeSection
              title="Groups"
              empty={
                groups.length === 0
                  ? 'No groups yet. Create them under Settings → Groups.'
                  : 'Not shared with a group.'
              }
              addLabel="Add a group"
              listLabel="Groups with access"
              levels={groupLevels}
              describe={(id) => describeGroup(groupsById.get(id), id)}
              addable={addableGroups}
              onChange={(id, level) =>
                setGroupLevels((current) => withLevel(current, id, level))
              }
            />

            <GranteeSection
              title="People"
              empty="Not shared with anyone in particular."
              addLabel="Add a person"
              listLabel="People with access"
              levels={people}
              describe={(id) => describePerson(usersById.get(id), id)}
              addable={addablePeople}
              onChange={(id, level) =>
                setPeople((current) => withLevel(current, id, level))
              }
            />

            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 rounded-md border bg-muted/20 px-3 py-2 text-xs text-muted-foreground">
              <dt className="font-medium text-foreground">Can view</dt>
              <dd>See it, find it, read its properties and events.</dd>
              <dt className="font-medium text-foreground">Can use</dt>
              <dd>
                Also change properties and run actions, with the stored
                credentials, which they never see.
              </dd>
            </dl>
          </div>
        )}

        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline">Cancel</Button>
          </DialogClose>
          <Button
            onClick={() => void save()}
            disabled={isLoading || isSaving || loadError !== null}
          >
            {isSaving ? 'Saving…' : 'Save'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
