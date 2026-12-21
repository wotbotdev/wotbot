'use client';

import { usePathname } from 'next/navigation';
import { Toaster } from 'sonner';
import { SessionProvider } from '@/components/session-provider';
import { ThemeProvider } from '@/components/theme-provider';
import { JobDetailProvider } from '@/components/jobs/job-detail-context';
import { JobNotificationsProvider } from '@/components/jobs/job-notifications-context';
import { JobTriggerToasts } from '@/components/jobs/job-trigger-toasts';
import { TooltipProvider } from '@/components/ui/tooltip';
import { isPlatformPath } from '@/lib/tenant-selection';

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
              <JobTriggerToasts />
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
