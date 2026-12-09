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
import { httpJson } from '@/lib/http-client';
import {
  fetchThingShares,
  saveThingShares,
  type ShareLevel,
} from '@/lib/things-api';

interface TenantUser {
  id: string;
  email: string;
  display_name: string;
  role: 'member' | 'admin' | 'platform_admin';
  is_active: boolean;
}

const NOT_SHARED = 'none';

const LEVELS: { value: ShareLevel; label: string }[] = [
  { value: 'view', label: 'Can view' },
  { value: 'use', label: 'Can use' },
];

function personName(user: TenantUser | undefined, userId: string): string {
  if (!user) return userId;
  return user.display_name || user.email;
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
  const [people, setPeople] = useState<Map<string, ShareLevel>>(new Map());
  const [isLoading, setIsLoading] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setIsLoading(true);
    setLoadError(null);
    Promise.all([
      fetchThingShares(thingId),
      httpJson<{ items: TenantUser[] }>('/users'),
    ])
      .then(([shares, userList]) => {
        if (cancelled) return;
        setUsers(userList.items);
        setEveryone(shares.find((s) => s.user_id === null)?.level ?? null);
        setPeople(
          new Map(
            shares
              .filter((s) => s.user_id !== null)
              .map((s) => [s.user_id as string, s.level]),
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

  // Admins already see and operate every Thing; sharing is for members.
  const addable = useMemo(
    () =>
      users.filter(
        (user) =>
          user.role === 'member' && user.is_active && !people.has(user.id),
      ),
    [people, users],
  );

  function setPerson(userId: string, level: ShareLevel | null) {
    setPeople((current) => {
      const next = new Map(current);
      if (level) next.set(userId, level);
      else next.delete(userId);
      return next;
    });
  }

  async function save() {
    setIsSaving(true);
    try {
      await saveThingShares(thingId, [
        ...(everyone ? [{ user_id: null, level: everyone }] : []),
        ...[...people].map(([user_id, level]) => ({ user_id, level })),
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
            is shared with them, in the Things list, in search and in chat.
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

            <div className="space-y-2">
              <p className="text-sm font-medium">People</p>
              {people.size === 0 ? (
                <p className="text-sm text-muted-foreground">
                  Not shared with anyone in particular.
                </p>
              ) : (
                <ul className="space-y-2" aria-label="People with access">
                  {[...people].map(([userId, level]) => {
                    const user = usersById.get(userId);
                    const name = personName(user, userId);
                    return (
                      <li
                        key={userId}
                        className="flex items-center justify-between gap-3"
                      >
                        <div className="min-w-0">
                          <p className="truncate text-sm">{name}</p>
                          {user && user.display_name ? (
                            <p className="truncate text-xs text-muted-foreground">
                              {user.email}
                            </p>
                          ) : null}
                        </div>
                        <div className="flex items-center gap-1">
                          <Select
                            value={level}
                            onValueChange={(value) =>
                              setPerson(userId, value as ShareLevel)
                            }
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
                                <SelectItem
                                  key={option.value}
                                  value={option.value}
                                >
                                  {option.label}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                          <Button
                            size="icon"
                            variant="ghost"
                            aria-label={`Stop sharing with ${name}`}
                            onClick={() => setPerson(userId, null)}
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
                <Select
                  value=""
                  onValueChange={(userId) => setPerson(userId, 'view')}
                >
                  <SelectTrigger size="sm" aria-label="Add a person">
                    <SelectValue placeholder="Add a person…" />
                  </SelectTrigger>
                  <SelectContent>
                    {addable.map((user) => (
                      <SelectItem key={user.id} value={user.id}>
                        {personName(user, user.id)}
                        {user.display_name ? ` · ${user.email}` : ''}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              ) : null}
            </div>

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
