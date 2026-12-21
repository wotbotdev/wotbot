'use client';

import { useState } from 'react';
import { LogOut, UserRound } from 'lucide-react';
import { toast } from 'sonner';

import { useSession } from '@/components/session-provider';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { SidebarMenuButton, SidebarMenuItem } from '@/components/ui/sidebar';

const ROLE_LABELS: Record<string, string> = {
  member: 'Member',
  admin: 'Tenant admin',
  platform_admin: 'Platform admin',
};

/** The signed-in user, with sign-out. Hidden when sign-in is off. */
export function AccountMenu() {
  const { user } = useSession();
  const [signingOut, setSigningOut] = useState(false);

  if (!user || user.auth_type !== 'session') {
    return null;
  }
  const name = user.preferred_username || user.email || 'Account';

  async function signOut() {
    setSigningOut(true);
    try {
      const res = await fetch('/api/auth/logout', { method: 'POST' });
      const body = (await res.json().catch(() => ({}))) as {
        logout_url?: unknown;
      };
      // End the provider's session too when it says how; otherwise the next
      // sign-in would go through without asking.
      window.location.assign(
        typeof body.logout_url === 'string' ? body.logout_url : '/login',
      );
    } catch {
      setSigningOut(false);
      toast.error('Could not sign out.');
    }
  }

  return (
    <SidebarMenuItem>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <SidebarMenuButton tooltip={name}>
            <UserRound />
            <span className="truncate">{name}</span>
          </SidebarMenuButton>
        </DropdownMenuTrigger>
        <DropdownMenuContent side="top" align="start" className="w-56">
          <DropdownMenuLabel className="space-y-0.5">
            <span className="block truncate">{name}</span>
            {user.email && user.email !== name && (
              <span className="block truncate text-xs font-normal text-muted-foreground">
                {user.email}
              </span>
            )}
            {user.role && (
              <span className="block text-xs font-normal text-muted-foreground">
                {ROLE_LABELS[user.role] ?? user.role}
              </span>
            )}
          </DropdownMenuLabel>
          <DropdownMenuSeparator />
          <DropdownMenuItem
            disabled={signingOut}
            onSelect={(event) => {
              event.preventDefault();
              void signOut();
            }}
          >
            <LogOut />
            Sign out
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </SidebarMenuItem>
  );
}
