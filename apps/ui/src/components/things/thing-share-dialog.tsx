'use client';

import { useEffect, useMemo, useState } from 'react';
import { Share2, X } from 'lucide-react';
import { toast } from 'sonner';

import { useSession } from '@/components/session-provider';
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
  fetchThingSharing,
  isForEveryone,
  saveThingShares,
  type ShareCandidates,
  type ShareLevel,
  type ThingShare,
} from '@/lib/things-api';
import { isVirtualThingId } from '@/lib/virtual-things';

const NOT_SHARED = 'none';
const NO_GROUP = 'none';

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

function members(count: number): string {
  return `${count} ${count === 1 ? 'member' : 'members'}`;
}

/** The shares as the dialog keys them, with the names the backend gave. */
function splitShares(shares: ThingShare[]) {
  return {
    everyone: shares.find(isForEveryone)?.level ?? null,
    groups: new Map(
      shares.flatMap((s) => (s.group_id ? [[s.group_id, s.level]] : [])),
    ) as Levels,
    people: new Map(
      shares.flatMap((s) => (s.user_id ? [[s.user_id, s.level]] : [])),
    ) as Levels,
    names: new Map(
      shares.flatMap((s) => {
        const id = s.group_id ?? s.user_id;
        return id && s.name ? [[id, s.name]] : [];
      }),
    ),
  };
}

/** The groups, or the people, with a share of their own. */
function GranteeSection({
  title,
  empty,
  addLabel,
  listLabel,
  levels,
  describe,
  fixed,
  addable,
  onChange,
}: {
  title: string;
  empty: string;
  addLabel: string;
  listLabel: string;
  levels: Levels;
  describe: (id: string) => Grantee;
  /** Shares that can be stopped but not changed. */
  fixed: (id: string) => boolean;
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
                    disabled={fixed(id)}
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

const NOBODY: ShareCandidates = { everyone: false, groups: [], people: [] };

/**
 * Who besides the tenant's admins may see a Thing, whether they may also
 * operate it, and which group's admins manage it. Saving replaces all of the
 * Thing's shares.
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
  const { can, user } = useSession();
  // Group admins move Things among their own groups only, never to none.
  const tenantWide = can('things:write');
  const movable = !isVirtualThingId(thingId);
  const [open, setOpen] = useState(false);
  const [candidates, setCandidates] = useState<ShareCandidates>(NOBODY);
  const [names, setNames] = useState<Map<string, string>>(new Map());
  const [original, setOriginal] = useState(() => splitShares([]));
  const [owner, setOwner] = useState<string | null>(null);
  const [ownerName, setOwnerName] = useState<string | null>(null);
  const [savedOwner, setSavedOwner] = useState<string | null>(null);
  const [everyone, setEveryone] = useState<ShareLevel | null>(null);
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
    fetchThingSharing(thingId)
      .then((sharing) => {
        if (cancelled) return;
        const split = splitShares(sharing.shares);
        setCandidates(sharing.may_share_with ?? NOBODY);
        setOriginal(split);
        setNames(split.names);
        setEveryone(split.everyone);
        setGroupLevels(split.groups);
        setPeople(split.people);
        setOwner(sharing.group?.id ?? null);
        setSavedOwner(sharing.group?.id ?? null);
        setOwnerName(sharing.group?.name ?? null);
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

  const groupsById = useMemo(
    () => new Map(candidates.groups.map((group) => [group.id, group])),
    [candidates],
  );
  const peopleById = useMemo(
    () => new Map(candidates.people.map((person) => [person.id, person])),
    [candidates],
  );

  function describeGroup(id: string): Grantee {
    const group = groupsById.get(id);
    if (group) return { id, name: group.name, hint: members(group.members) };
    return { id, name: names.get(id) ?? 'Another group' };
  }

  function describePerson(id: string): Grantee {
    const person = peopleById.get(id);
    if (person) return { id, name: person.name, hint: person.email };
    return { id, name: names.get(id) ?? 'Someone outside your groups' };
  }

  // Admins already see and operate every Thing; sharing is for members.
  const addablePeople = candidates.people
    .filter((person) => !people.has(person.id) && person.id !== user?.user_id)
    .map((person) => describePerson(person.id));
  const addableGroups = candidates.groups
    .filter((group) => !groupLevels.has(group.id))
    .map((group) => describeGroup(group.id));
  // Whom a group admin may not share with, they may still stop sharing with.
  const groupFixed = (id: string) => !groupsById.has(id);
  const personFixed = (id: string) => !peopleById.has(id);
  const everyoneLevels = candidates.everyone
    ? LEVELS
    : LEVELS.filter((level) => level.value === original.everyone);

  const ownerChoices = tenantWide
    ? candidates.groups
    : (user?.administers ?? []);

  async function save() {
    setIsSaving(true);
    try {
      const saved = await saveThingShares(
        thingId,
        [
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
        ],
        owner === savedOwner ? undefined : owner,
      );
      toast.success(
        saved.group && saved.group.id !== savedOwner
          ? `${thingTitle} now belongs to ${saved.group.name}`
          : `Sharing of ${thingTitle} saved`,
      );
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
            The tenant&apos;s admins see and operate every Thing, and the admins
            of its group manage it. Members see a Thing only once it is shared
            with them, one of their groups or everyone.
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
            {movable && (tenantWide || ownerChoices.length > 1) ? (
              <div className="flex items-center justify-between gap-3">
                <div>
                  <p className="text-sm font-medium">Belongs to</p>
                  <p className="text-xs text-muted-foreground">
                    Its admins change it, share it and keep its credentials
                  </p>
                </div>
                <Select
                  value={owner ?? NO_GROUP}
                  onValueChange={(value) =>
                    setOwner(value === NO_GROUP ? null : value)
                  }
                >
                  <SelectTrigger
                    size="sm"
                    className="w-44"
                    aria-label="Group the Thing belongs to"
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {tenantWide ? (
                      <SelectItem value={NO_GROUP}>No group</SelectItem>
                    ) : null}
                    {owner && !ownerChoices.some((g) => g.id === owner) ? (
                      <SelectItem value={owner}>
                        {ownerName ?? 'Another group'}
                      </SelectItem>
                    ) : null}
                    {ownerChoices.map((group) => (
                      <SelectItem key={group.id} value={group.id}>
                        {group.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            ) : ownerName ? (
              <p className="text-sm text-muted-foreground">
                Belongs to <span className="text-foreground">{ownerName}</span>
              </p>
            ) : null}

            <div className="flex items-center justify-between gap-3">
              <div>
                <p className="text-sm font-medium">Everyone in this tenant</p>
                <p className="text-xs text-muted-foreground">
                  Including people invited later
                </p>
              </div>
              <Select
                value={everyone ?? NOT_SHARED}
                disabled={everyoneLevels.length === 0}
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
                  {everyoneLevels.map((level) => (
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
                candidates.groups.length === 0 && tenantWide
                  ? 'No groups yet. Create them under Settings → Groups.'
                  : 'Not shared with a group.'
              }
              addLabel="Add a group"
              listLabel="Groups with access"
              levels={groupLevels}
              describe={describeGroup}
              fixed={groupFixed}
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
              describe={describePerson}
              fixed={personFixed}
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
