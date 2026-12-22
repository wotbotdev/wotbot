'use client';

import { Toaster } from 'sonner';
import { SessionProvider } from '@/components/session-provider';
import { ThemeProvider } from '@/components/theme-provider';
import { TooltipProvider } from '@/components/ui/tooltip';

export function Providers({ children }: { children: React.ReactNode }) {
  return (
    <ThemeProvider defaultTheme="system">
      <SessionProvider>
        <TooltipProvider>{children}</TooltipProvider>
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
