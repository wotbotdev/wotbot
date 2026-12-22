'use client';

import { useEffect, useState } from 'react';

import { EmbeddedSignIn, Message } from '@/components/embedded-sign-in';
import { PanelShareDialog } from '@/components/panels/panel-share-dialog';
import { ThingShareDialog } from '@/components/things/thing-share-dialog';
import { type Shared, sharePath } from '@/lib/embed';
import { fetchPanel } from '@/lib/panels-api';
import { fetchThing, managesThing } from '@/lib/things-api';

/** The sharing dialog of a Thing or panel for another site's page. */
export function EmbeddedSharing({
  shared,
  tenantId,
  signInTried,
}: {
  shared: Shared;
  tenantId?: string;
  signInTried: boolean;
}) {
  const id = encodeURIComponent(shared.id);
  return (
    <EmbeddedSignIn
      own={sharePath(shared, tenantId)}
      signInTo={
        shared.kind === 'thing' ? `/things/${id}` : `/panels?panelId=${id}`
      }
      signInTried={signInTried}
      tenantId={tenantId}
      text={`Sign in to WoTBot to share this ${shared.kind}.`}
    >
      {() => <OwnSharing id={shared.id} kind={shared.kind} />}
    </EmbeddedSignIn>
  );
}

function OwnSharing({ kind, id }: Shared) {
  const [title, setTitle] = useState<string | null>();
  const [closed, setClosed] = useState(false);
  useEffect(() => {
    let current = true;
    const found = kind === 'thing' ? fetchThing(id) : fetchPanel(id);
    found
      .then((it) => {
        // Who may not share it is told so by the page, not by a failing form.
        if (current) setTitle(managesThing(it) ? it.title || id : null);
      })
      .catch(() => current && setTitle(null));
    return () => {
      current = false;
    };
  }, [kind, id]);

  if (closed) return <Message text="You can close this now." />;
  if (title === undefined) return null;
  if (title === null) {
    return (
      <Message
        text={`You cannot share this ${kind}. It may have been deleted, or it is only shared with you.`}
      />
    );
  }

  function onClose(saved: boolean) {
    setClosed(true);
    // Says nothing about what was shared, so any site framing this may hear it.
    // Which sites may frame it is up to EMBED_FRAME_ANCESTORS.
    window.parent.postMessage({ type: 'wotbot:sharing-closed', saved }, '*');
  }
  return kind === 'thing' ? (
    <ThingShareDialog onClose={onClose} thingId={id} thingTitle={title} />
  ) : (
    <PanelShareDialog onClose={onClose} panelId={id} panelTitle={title} />
  );
}
