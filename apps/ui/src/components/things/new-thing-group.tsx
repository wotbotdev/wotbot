'use client';

import { useState } from 'react';

import { useSession } from '@/components/session-provider';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { ThingGroup } from '@/lib/things-api';

/**
 * The group a new Thing will belong to. Group admins add Things to one of the
 * groups they administer: the only one, or the one they choose. The tenant's
 * admins add them to no group and can move them in the share dialog.
 */
export function useNewThingGroup() {
  const { can, user } = useSession();
  const choices: ThingGroup[] = can('things:write')
    ? []
    : (user?.administers ?? []);
  const [chosen, setChosen] = useState<string | undefined>();
  const groupId =
    chosen && choices.some((group) => group.id === chosen)
      ? chosen
      : choices.length === 1
        ? choices[0].id
        : undefined;
  return {
    choices,
    groupId,
    setGroupId: setChosen,
    /** Whether a group must still be chosen before adding. */
    missing: choices.length > 1 && groupId === undefined,
  };
}

export function NewThingGroupSelect({
  choices,
  value,
  onChange,
}: {
  choices: ThingGroup[];
  value: string | undefined;
  onChange: (groupId: string) => void;
}) {
  if (choices.length === 0) return null;
  if (choices.length === 1) {
    return (
      <span className="text-xs text-muted-foreground">
        Adds to {choices[0].name}
      </span>
    );
  }
  return (
    <Select value={value ?? ''} onValueChange={onChange}>
      <SelectTrigger
        size="sm"
        className="w-44"
        aria-label="Group the new Thing belongs to"
      >
        <SelectValue placeholder="Choose a group…" />
      </SelectTrigger>
      <SelectContent>
        {choices.map((group) => (
          <SelectItem key={group.id} value={group.id}>
            {group.name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
