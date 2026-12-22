'use client';

import { Share2 } from 'lucide-react';
import { useEffect, useState } from 'react';
import { toast } from 'sonner';

import { useSession } from '@/components/session-provider';
import {
  FILLS_FRAME,
  type Grantee,
  GranteeSection,
  LEVELS,
  type Levels,
  members,
  withLevel,
} from '@/components/sharing/grantee-section';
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
  type PanelSharing,
  type PanelThing,
  fetchPanelSharing,
  savePanelShares,
} from '@/lib/panels-api';
import { EVERYONE, panelShares, shareKey } from '@/lib/panel-shares';
import type { ShareLevel } from '@/lib/things-api';

const NOT_SHARED = 'none';

const OPERATIONS: Record<string, string> = {
  readProperty: 'read',
  observeProperty: 'follow changes',
  subscribeEvent: 'receive events',
  writeProperty: 'write',
  invokeAction: 'run actions',
};

function describeUse({ capabilities }: PanelThing): string {
  return capabilities
    .map(({ ops, affordances }) => {
      const what = ops.map((op) => OPERATIONS[op] ?? op).join(', ');
      return `${what}: ${affordances.length ? affordances.join(', ') : 'everything it offers'}`;
    })
    .join('; ');
}

/** With whom a panel is shared, and whether that opens up its Things. */
export function PanelShareDialog({
  panelId,
  panelTitle,
  onClose,
}: {
  panelId: string;
  panelTitle: string;
  /** Shows only the dialog, filling a frame, and says when it is done. */
  onClose?: (saved: boolean) => void;
}) {
  const [open, setOpen] = useState(Boolean(onClose));
  function close(saved: boolean) {
    setOpen(false);
    onClose?.(saved);
  }
  return (
    <Dialog
      open={open}
      onOpenChange={(on) => (on ? setOpen(on) : close(false))}
    >
      {onClose ? null : (
        <DialogTrigger asChild>
          <Button size="sm" type="button" variant="ghost">
            <Share2 className="size-3.5" />
            <span className="hidden sm:inline">Share</span>
          </Button>
        </DialogTrigger>
      )}
      <DialogContent
        showCloseButton={!onClose}
        className={
          onClose ? FILLS_FRAME : 'max-h-[90vh] overflow-y-auto sm:max-w-lg'
        }
      >
        <DialogHeader>
          <DialogTitle>Share {panelTitle}</DialogTitle>
          <DialogDescription>
            People open the panel with their own sign-in and always see its
            current version. They cannot change it.
          </DialogDescription>
        </DialogHeader>
        <LoadedShares
          panelId={panelId}
          onSaved={() => {
            toast.success(`Sharing of ${panelTitle} saved`);
            close(true);
          }}
        />
      </DialogContent>
    </Dialog>
  );
}

/** Reads the shares each time the dialog opens. */
function LoadedShares({
  panelId,
  onSaved,
}: {
  panelId: string;
  onSaved: () => void;
}) {
  const [sharing, setSharing] = useState<PanelSharing | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    fetchPanelSharing(panelId)
      .then((found) => current && setSharing(found))
      .catch(
        (error) =>
          current &&
          setLoadError(
            error instanceof Error ? error.message : 'Could not load shares',
          ),
      );
    return () => {
      current = false;
    };
  }, [panelId]);

  if (loadError) return <p className="text-sm text-destructive">{loadError}</p>;
  if (!sharing) {
    return (
      <div className="space-y-2">
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-10 w-full" />
      </div>
    );
  }
  return <ShareForm panelId={panelId} sharing={sharing} onSaved={onSaved} />;
}

function ShareForm({
  panelId,
  sharing,
  onSaved,
}: {
  panelId: string;
  sharing: PanelSharing;
  onSaved: () => void;
}) {
  const { user } = useSession();
  const { may_share_with: candidates, things } = sharing;
  const [levels, setLevels] = useState<Levels>(
    () => new Map(sharing.shares.map((s) => [shareKey(s), s.level])),
  );
  // Whoever has the panel including its Things.
  const [included, setIncluded] = useState<Set<string>>(
    () =>
      new Set(sharing.shares.filter((s) => s.includes_things).map(shareKey)),
  );
  const [approve, setApprove] = useState(false);
  const [isSaving, setIsSaving] = useState(false);

  const original = new Map(sharing.shares.map((s) => [shareKey(s), s]));
  const groups = new Map(candidates.groups.map((g) => [`g:${g.id}`, g]));
  const people = new Map(candidates.people.map((p) => [`u:${p.id}`, p]));
  const outdated = sharing.shares.some(
    (s) => s.outdated && levels.has(shareKey(s)),
  );

  function describe(key: string): Grantee {
    const group = groups.get(key);
    if (group) {
      return { id: key, name: group.name, hint: members(group.members) };
    }
    const person = people.get(key);
    if (person) return { id: key, name: person.name, hint: person.email };
    const name = original.get(key)?.name;
    return {
      id: key,
      name:
        name ??
        (key.startsWith('g:')
          ? 'Another group'
          : 'Someone outside your groups'),
    };
  }

  function change(key: string, level: ShareLevel | null) {
    setLevels((current) => withLevel(current, key, level));
    if (!level) include(key, false);
  }

  function include(key: string, on: boolean) {
    setIncluded((current) => {
      const next = new Set(current);
      if (on) next.add(key);
      else next.delete(key);
      return next;
    });
  }

  const section = (prefix: string) =>
    new Map([...levels].filter(([key]) => key.startsWith(prefix)));
  const addable = (known: Map<string, unknown>) =>
    [...known.keys()]
      .filter((key) => !levels.has(key) && key !== `u:${user?.user_id}`)
      .map(describe);
  const known = (key: string) =>
    key === EVERYONE
      ? candidates.everyone
      : Boolean(groups.get(key) ?? people.get(key));
  const mayInclude = (key: string) =>
    sharing.may_include_things &&
    (key === EVERYONE
      ? candidates.everyone
      : Boolean((groups.get(key) ?? people.get(key))?.things));

  async function save() {
    setIsSaving(true);
    try {
      await savePanelShares(panelId, {
        version_id: sharing.version_id,
        approve_changes: approve,
        shares: panelShares(levels, included),
      });
      onSaved();
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : 'Could not save sharing',
      );
      setIsSaving(false);
    }
  }

  const everyone = levels.get(EVERYONE);
  return (
    <>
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
            disabled={!candidates.everyone && !everyone}
            onValueChange={(value) =>
              change(
                EVERYONE,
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
              {LEVELS.filter(
                ({ value }) => candidates.everyone || value === everyone,
              ).map(({ value, label }) => (
                <SelectItem key={value} value={value}>
                  {label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <GranteeSection
          title="Groups"
          empty="Not shared with a group."
          addLabel="Add a group"
          listLabel="Groups with access"
          levels={section('g:')}
          describe={describe}
          fixed={(key) => !known(key)}
          addable={addable(groups)}
          onChange={change}
        />
        <GranteeSection
          title="People"
          empty="Not shared with anyone in particular."
          addLabel="Add a person"
          listLabel="People with access"
          levels={section('u:')}
          describe={describe}
          fixed={(key) => !known(key)}
          addable={addable(people)}
          onChange={change}
        />

        {things.length > 0 && levels.size > 0 ? (
          <fieldset className="space-y-2 rounded-md border border-border px-3 py-2">
            <legend className="px-1 text-sm font-medium">
              Include access to its Things
            </legend>
            <p className="text-xs text-muted-foreground">
              Without it, the panel reaches only Things that people have access
              to themselves. With it, the panel also works for them with these
              Things, as far as its creator may use them:
            </p>
            <ul className="space-y-1 text-xs" aria-label="Things of this panel">
              {things.map((thing) => (
                <li key={thing.id}>
                  <span className="font-medium">{thing.title ?? thing.id}</span>{' '}
                  <span className="text-muted-foreground">
                    ({describeUse(thing)})
                  </span>
                </li>
              ))}
            </ul>
            {[...levels.keys()].map((key) => (
              <label
                key={key}
                className="flex items-center gap-2 text-sm has-disabled:text-muted-foreground"
              >
                <input
                  type="checkbox"
                  className="size-4 accent-primary"
                  checked={included.has(key)}
                  disabled={!mayInclude(key)}
                  onChange={(event) => include(key, event.target.checked)}
                />
                {key === EVERYONE ? 'Everyone' : describe(key).name}
              </label>
            ))}
            {!sharing.may_include_things ? (
              <p className="text-xs text-muted-foreground">
                Only someone who manages all of these Things can include them.
              </p>
            ) : null}
            {outdated ? (
              <div className="rounded-md bg-muted/40 p-2 text-xs">
                <p>
                  The panel does more now than when it was shared. The people
                  above do not have access to what was added.
                </p>
                {sharing.may_include_things ? (
                  <label className="mt-1 flex items-center gap-2">
                    <input
                      type="checkbox"
                      className="size-4 accent-primary"
                      checked={approve}
                      onChange={(event) => setApprove(event.target.checked)}
                    />
                    Include everything listed above
                  </label>
                ) : null}
              </div>
            ) : null}
          </fieldset>
        ) : null}
        {sharing.has_data ? (
          <p className="text-xs text-muted-foreground">
            This panel contains saved data. Everyone you share it with can see
            all of it.
          </p>
        ) : null}
      </div>
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline">Cancel</Button>
        </DialogClose>
        <Button onClick={() => void save()} disabled={isSaving}>
          {isSaving ? 'Saving…' : 'Save'}
        </Button>
      </DialogFooter>
    </>
  );
}
