'use client';

import { Suspense } from 'react';
import { useParams, usePathname } from 'next/navigation';
import { AppShell } from '@/components/app-shell';
import { PlatformNavigation, usePlatformSection } from './navigation';

function PlatformLayout({ children }: { children: React.ReactNode }) {
  const section = usePlatformSection();
  const pathname = usePathname();
  const { id } = useParams<{ id?: string }>();
  const breadcrumbs =
    pathname === '/platform'
      ? [{ label: section.label }]
      : [
          { label: 'Tenants', href: '/platform' },
          { label: id || 'New tenant' },
        ];
  return (
    <AppShell navigation={<PlatformNavigation />} breadcrumbs={breadcrumbs}>
      {children}
    </AppShell>
  );
}

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <Suspense fallback={null}>
      <PlatformLayout>{children}</PlatformLayout>
    </Suspense>
  );
}
