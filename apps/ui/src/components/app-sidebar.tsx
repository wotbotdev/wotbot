'use client';

import Link from 'next/link';
import { usePathname } from 'next/navigation';
import {
  Bot,
  DatabaseZap,
  LayoutDashboard,
  LayoutPanelTop,
  Settings,
} from 'lucide-react';
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from '@/components/ui/sidebar';
import { APP_VERSION } from '@/lib/app-version';

import { AccountMenu } from '@/components/account-menu';
import { useSession } from '@/components/session-provider';

export function AppSidebar({ navigation }: { navigation?: React.ReactNode }) {
  const { user, login } = useSession();
  const platform = user?.context === 'platform';
  const pathname = usePathname();
  return (
    <Sidebar variant="floating" collapsible="icon">
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton asChild size="lg" tooltip="WoTBot">
              <Link href={platform ? '/platform' : '/'}>
                <div className="flex size-8 items-center justify-center rounded-lg bg-sidebar-primary text-sidebar-primary-foreground">
                  <Bot className="size-4" />
                </div>
                <div className="grid flex-1 text-left text-sm leading-tight group-data-[collapsible=icon]:hidden">
                  <span className="truncate text-base font-semibold">
                    WoTBot
                  </span>
                  <span
                    className="truncate text-xs"
                    title={`Build ${APP_VERSION}`}
                  >
                    {APP_VERSION}
                  </span>
                </div>
              </Link>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
        <div
          className="truncate px-2 text-sm font-medium group-data-[collapsible=icon]:hidden"
          title={user?.tenant_id ?? undefined}
        >
          {platform
            ? 'Platform administration'
            : user?.tenant_title || user?.tenant_id}
        </div>
      </SidebarHeader>

      {platform ? (
        <SidebarContent>{navigation}</SidebarContent>
      ) : (
        <WorkspaceNavigation />
      )}

      <SidebarFooter>
        {platform && login === 'none' && (
          <p className="px-2 text-xs text-muted-foreground group-data-[collapsible=icon]:hidden">
            Development · Sign-in off
          </p>
        )}
        <SidebarMenu>
          {!platform && (
            <SidebarMenuItem>
              <SidebarMenuButton
                asChild
                isActive={pathname.startsWith('/settings')}
                tooltip="Settings"
              >
                <Link href="/settings">
                  <Settings />
                  <span>Settings</span>
                </Link>
              </SidebarMenuButton>
            </SidebarMenuItem>
          )}
          <AccountMenu />
        </SidebarMenu>
      </SidebarFooter>
    </Sidebar>
  );
}

// Shown inside a tenant workspace; platform administration brings its own.
function WorkspaceNavigation() {
  const { can, enabled } = useSession();
  const pathname = usePathname();

  return (
    <SidebarContent>
      <SidebarGroup>
        <SidebarGroupLabel>Catalog</SidebarGroupLabel>
        <SidebarGroupContent>
          <SidebarMenu>
            {enabled('external_discovery') && can('sources:manage') && (
              <SidebarMenuItem>
                <SidebarMenuButton
                  asChild
                  isActive={pathname.startsWith('/sources')}
                  tooltip="Sources"
                >
                  <Link href="/sources">
                    <DatabaseZap />
                    <span>Sources</span>
                  </Link>
                </SidebarMenuButton>
              </SidebarMenuItem>
            )}
            <SidebarMenuItem>
              <SidebarMenuButton
                asChild
                isActive={pathname.startsWith('/things')}
                tooltip="Things"
              >
                <Link href="/things">
                  <LayoutDashboard />
                  <span>Things</span>
                </Link>
              </SidebarMenuButton>
            </SidebarMenuItem>
            {enabled('panels') && (
              <SidebarMenuItem>
                <SidebarMenuButton
                  asChild
                  isActive={pathname.startsWith('/panels')}
                  tooltip="Panels"
                >
                  <Link href="/panels">
                    <LayoutPanelTop />
                    <span>Panels</span>
                  </Link>
                </SidebarMenuButton>
              </SidebarMenuItem>
            )}
          </SidebarMenu>
        </SidebarGroupContent>
      </SidebarGroup>
    </SidebarContent>
  );
}
