'use client';

import { Suspense } from 'react';
import { usePathname, useSearchParams } from 'next/navigation';
import { Toaster } from 'sonner';
import { SessionProvider } from '@/components/session-provider';
import { ThemeProvider } from '@/components/theme-provider';
import { JobDetailProvider } from '@/components/jobs/job-detail-context';
import { JobNotificationsProvider } from '@/components/jobs/job-notifications-context';
import { JobTriggerToasts } from '@/components/jobs/job-trigger-toasts';
import { TooltipProvider } from '@/components/ui/tooltip';
import { isPlatformPath } from '@/lib/tenant-selection';
import { isEmbedDisabledValue } from '@/lib/embed-chat';

function isEmbedChatPath(pathname: string | null): boolean {
  return (
    pathname === '/embed/chat' || pathname?.startsWith('/embed/chat/') === true
  );
}

function JobTriggerToastsGate() {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const embedJobEventsDisabled =
    isEmbedChatPath(pathname) &&
    isEmbedDisabledValue(searchParams?.get('jobEvents') ?? null);

  return <JobTriggerToasts enabled={!embedJobEventsDisabled} />;
}

export function Providers({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  return (
    <ThemeProvider defaultTheme="system">
      <SessionProvider>
        {isPlatformPath(pathname) || pathname === '/login' ? (
          <TooltipProvider>{children}</TooltipProvider>
        ) : (
          <JobDetailProvider>
            <JobNotificationsProvider>
              <Suspense fallback={null}>
                <JobTriggerToastsGate />
              </Suspense>
              <TooltipProvider>{children}</TooltipProvider>
            </JobNotificationsProvider>
          </JobDetailProvider>
        )}
      </SessionProvider>
      <Toaster
        closeButton
        richColors
        expand
        toastOptions={{ style: { width: '24rem' } }}
      />
    </ThemeProvider>
  );
}
