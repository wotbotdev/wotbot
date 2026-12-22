'use client';

import { Suspense } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import {
  KeyRound,
  Settings,
  Users,
  UsersRound,
  type LucideIcon,
} from 'lucide-react';

import { AppShell } from '@/components/app-shell';
import { ApiKeysPanel } from '@/components/settings/api-keys-panel';
import { GroupsPanel } from '@/components/settings/groups-panel';
import { UsersPanel } from '@/components/settings/users-panel';
import { useSession } from '@/components/session-provider';
import {
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from '@/components/ui/sidebar';

const SETTINGS_TABS = ['users', 'groups', 'api-keys'] as const;

type SettingsTab = (typeof SETTINGS_TABS)[number];

function isSettingsTab(value: string | null): value is SettingsTab {
  return value !== null && SETTINGS_TABS.includes(value as SettingsTab);
}

const settingsNavItems: Array<{
  description: string;
  icon: LucideIcon;
  label: string;
  tab: SettingsTab;
  /** Hidden from users without this scope. */
  scope?: string;
}> = [
  {
    description: 'Invite people and set their roles',
    icon: Users,
    label: 'Users',
    tab: 'users',
    scope: 'users:manage',
  },
  {
    description: 'Group people to share Things with them',
    icon: UsersRound,
    label: 'Groups',
    tab: 'groups',
    scope: 'users:manage',
  },
  {
    description: 'Manage programmatic access',
    icon: KeyRound,
    label: 'API keys',
    tab: 'api-keys',
    scope: 'keys:manage',
  },
];

export default function SettingsPage() {
  return (
    <AppShell>
      <div className="mx-auto w-full max-w-7xl space-y-6">
        <div className="flex flex-col gap-4 md:flex-row md:items-start md:justify-between">
          <div className="min-w-0 space-y-1">
            <div className="flex min-w-0 items-center gap-2">
              <Settings className="size-5 shrink-0 text-muted-foreground" />
              <h1 className="truncate text-2xl font-semibold tracking-tight">
                Settings
              </h1>
            </div>
            <p className="max-w-3xl text-sm text-muted-foreground">
              Manage people, groups and API keys.
            </p>
          </div>
        </div>

        <Suspense fallback={<SettingsTabLayout activeTab={null} loading />}>
          <SettingsContent />
        </Suspense>
      </div>
    </AppShell>
  );
}

function SettingsContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { can } = useSession();
  const requestedTab = searchParams.get('tab');
  const permitted = settingsNavItems.filter(
    (item) => !item.scope || can(item.scope),
  );
  const activeTab: SettingsTab | null =
    isSettingsTab(requestedTab) &&
    permitted.some((item) => item.tab === requestedTab)
      ? requestedTab
      : (permitted[0]?.tab ?? null);

  const handleTabChange = (tab: SettingsTab) => {
    const nextParams = new URLSearchParams(searchParams);
    nextParams.set('tab', tab);
    router.replace(`/settings?${nextParams.toString()}`, { scroll: false });
  };

  return (
    <SettingsTabLayout activeTab={activeTab} onTabChange={handleTabChange} />
  );
}

function SettingsTabLayout({
  activeTab,
  loading = false,
  onTabChange,
}: {
  activeTab: SettingsTab | null;
  loading?: boolean;
  onTabChange?: (tab: SettingsTab) => void;
}) {
  const { can } = useSession();
  const visibleItems = settingsNavItems.filter(
    (item) => !item.scope || can(item.scope),
  );
  return (
    <div className="flex flex-col gap-6 lg:flex-row lg:items-start">
      <aside className="lg:sticky lg:top-4 lg:w-56 lg:shrink-0">
        <nav aria-label="Settings sections">
          <SidebarMenu>
            {visibleItems.map(({ description, icon: Icon, label, tab }) => (
              <SidebarMenuItem key={tab}>
                <SidebarMenuButton
                  disabled={!onTabChange}
                  isActive={activeTab === tab}
                  onClick={() => onTabChange?.(tab)}
                  tooltip={label}
                >
                  <Icon />
                  <span>{label}</span>
                  <span className="sr-only">{description}</span>
                </SidebarMenuButton>
              </SidebarMenuItem>
            ))}
          </SidebarMenu>
        </nav>
      </aside>

      <div className="min-w-0 flex-1">
        {loading ? (
          <p className="text-sm text-muted-foreground">Loading settings...</p>
        ) : activeTab === null ? (
          <p className="text-sm text-muted-foreground">
            Your role has no settings to manage here.
          </p>
        ) : activeTab === 'users' ? (
          <UsersPanel />
        ) : activeTab === 'groups' ? (
          <GroupsPanel />
        ) : (
          <ApiKeysPanel />
        )}
      </div>
    </div>
  );
}
