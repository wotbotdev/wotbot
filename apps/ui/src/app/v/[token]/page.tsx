import type { Metadata } from 'next';

import { ViewBody } from '@/components/views/view-body';
import { panelTicket } from '@/lib/panel-ticket';
import { describeView } from '@/lib/views';

export const metadata: Metadata = {
  title: 'WoTBot view',
  referrer: 'no-referrer',
  robots: { index: false, follow: false },
};

// A panel, chart or picture of an agent result, shown by its view link alone.
export default async function ViewPage(props: PageProps<'/v/[token]'>) {
  const { token } = await props.params;
  const view = await describeView(token);
  if (!view) {
    return (
      <main className="flex h-full items-center justify-center p-8">
        <div className="max-w-md text-center">
          <h1 className="text-lg font-medium">This view is not available</h1>
          <p className="mt-2 text-sm text-muted-foreground">
            The link is invalid, or what it showed was removed, has expired or
            is no longer shared with its owner. Ask for the result again.
          </p>
        </div>
      </main>
    );
  }
  return (
    <ViewBody
      token={token}
      view={view}
      ticket={view.panel ? panelTicket(view.panel.id, token) : undefined}
    />
  );
}
