import type { Metadata } from 'next';
import { notFound } from 'next/navigation';

import { EmbeddedSharing } from '@/components/sharing/embedded-sharing';
import { getFirstSearchParam } from '@/lib/return-to';

export const metadata: Metadata = {
  title: 'WoTBot sharing',
  referrer: 'no-referrer',
  robots: { index: false, follow: false },
};

// The sharing dialog inside another site of the same domain, for one Thing
// (?thing=) or panel (?panel=). Whoever opens it uses their own sign-in.
export default async function EmbeddedSharingPage(
  props: PageProps<'/embed/share'>,
) {
  const search = await props.searchParams;
  const thing = getFirstSearchParam(search.thing);
  const id = thing ?? getFirstSearchParam(search.panel);
  if (!id) notFound();
  return (
    <EmbeddedSharing
      shared={{ kind: thing ? 'thing' : 'panel', id }}
      signInTried={search.signIn === 'failed'}
      tenantId={getFirstSearchParam(search.tenant)}
    />
  );
}
