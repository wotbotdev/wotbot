import type { Metadata } from 'next';

import { EmbeddedPanel } from '@/components/panels/embedded-panel';
import { getFirstSearchParam } from '@/lib/return-to';

export const metadata: Metadata = {
  title: 'WoTBot panel',
  referrer: 'no-referrer',
  robots: { index: false, follow: false },
};

// A saved panel inside another site of the same domain. The address grants
// nothing: whoever opens it uses their own sign-in.
export default async function EmbeddedPanelPage(
  props: PageProps<'/embed/panels/[id]'>,
) {
  const { id } = await props.params;
  const search = await props.searchParams;
  return (
    <EmbeddedPanel
      panelId={id}
      signInTried={search.signIn === 'failed'}
      tenantId={getFirstSearchParam(search.tenant)}
    />
  );
}
