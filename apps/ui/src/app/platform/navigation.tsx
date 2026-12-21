'use client';

import Link from 'next/link';
import { usePathname, useSearchParams } from 'next/navigation';
import {
  Building2,
  Cpu,
  ShieldCheck,
  Info,
  KeyRound,
  ScrollText,
} from 'lucide-react';
import {
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarMenu,
  SidebarMenuItem,
  SidebarMenuButton,
  useSidebar,
} from '@/components/ui/sidebar';

const sections = [
  { id: 'tenants', label: 'Tenants', icon: Building2 },
  {
    id: 'authentication',
    label: 'Authentication providers',
    icon: ShieldCheck,
  },
  { id: 'profiles', label: 'Inference profiles', icon: Cpu },
  { id: 'keys', label: 'Platform keys', icon: KeyRound },
  { id: 'audit', label: 'Audit log', icon: ScrollText },
  { id: 'system', label: 'System info', icon: Info },
] as const;

export function usePlatformSection() {
  const pathname = usePathname();
  const search = useSearchParams();
  const tab = pathname === '/platform' ? search.get('tab') : null;
  return sections.find((section) => section.id === tab) ?? sections[0];
}

export function PlatformNavigation() {
  const current = usePlatformSection();
  const { setOpenMobile } = useSidebar();
  return (
    <SidebarGroup>
      <SidebarGroupLabel>Management</SidebarGroupLabel>
      <SidebarGroupContent>
        <nav aria-label="Platform sections">
          <SidebarMenu>
            {sections.map(({ label, id, icon: Icon }) => (
              <SidebarMenuItem key={id}>
                <SidebarMenuButton
                  asChild
                  isActive={current.id === id}
                  tooltip={label}
                >
                  <Link
                    href={
                      id === 'tenants' ? '/platform' : '/platform?tab=' + id
                    }
                    aria-current={current.id === id ? 'page' : undefined}
                    onClick={() => setOpenMobile(false)}
                  >
                    <Icon />
                    <span>{label}</span>
                  </Link>
                </SidebarMenuButton>
              </SidebarMenuItem>
            ))}
          </SidebarMenu>
        </nav>
      </SidebarGroupContent>
    </SidebarGroup>
  );
}
