import { X } from 'lucide-react';

import { Button } from '@/components/ui/button';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { ShareLevel } from '@/lib/things-api';

/** For a sharing dialog that is all a frame of another site shows. */
export const FILLS_FRAME =
  'h-dvh max-w-none content-start overflow-y-auto rounded-none ring-0 sm:max-w-none';

export const LEVELS: { value: ShareLevel; label: string }[] = [
  { value: 'view', label: 'Can view' },
  { value: 'use', label: 'Can use' },
];

export interface Grantee {
  id: string;
  name: string;
  hint?: string;
}

export type Levels = Map<string, ShareLevel>;

export function withLevel(
  levels: Levels,
  id: string,
  level: ShareLevel | null,
): Levels {
  const next = new Map(levels);
  if (level) next.set(id, level);
  else next.delete(id);
  return next;
}

export function members(count: number): string {
  return `${count} ${count === 1 ? 'member' : 'members'}`;
}

/** The groups, or the people, with a share of their own. */
export function GranteeSection({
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
