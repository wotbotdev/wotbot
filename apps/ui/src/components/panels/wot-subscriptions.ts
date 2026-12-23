const MAX_RETRY_MS = 60_000;

export type SubscribeOutcome =
  | { ok: true; subscriptionId: string }
  /** `status` is absent when no response arrived. */
  | { ok: false; error?: string; status?: number };

type Entry = {
  subscribe: () => Promise<SubscribeOutcome>;
  /** The runtime's current ID, or null while there is none. */
  runtimeId: string | null;
  /** Renewals since the last delivery; paces the next one. */
  renewals: number;
  timer?: ReturnType<typeof setTimeout>;
};

type Connections = {
  /** Opens one event stream for these subscriptions. */
  open: (runtimeIds: string[]) => EventTarget & { close: () => void };
  remove: (runtimeId: string) => Promise<{ ok: boolean; error?: string }>;
  deliver: (panelId: string, payload: Record<string, unknown>) => void;
};

function parse(event: Event): Record<string, unknown> | null {
  try {
    const payload = JSON.parse((event as MessageEvent).data);
    return payload && typeof payload.subscriptionId === 'string'
      ? payload
      : null;
  } catch {
    return null;
  }
}

/** Whether asking again cannot help, e.g. the Thing is gone or not shared. */
function isFinal(status: number | undefined): boolean {
  return (
    status !== undefined &&
    status >= 400 &&
    status < 500 &&
    ![401, 408, 429].includes(status)
  );
}

/**
 * Keeps a panel's subscriptions going under the IDs the panel knows.
 *
 * The runtime ends a subscription nobody listened to for a while (a laptop
 * asleep) and forgets all of them when it restarts. The event stream says so,
 * and this subscribes again and maps the new ID to the panel's.
 */
export function createWotSubscriptions(connections: Connections) {
  const entries = new Map<string, Entry>();
  let stream: ReturnType<Connections['open']> | null = null;
  let closed = false;

  function runtimeIds(): string[] {
    const ids = new Set<string>();
    for (const { runtimeId } of entries.values()) {
      if (runtimeId) ids.add(runtimeId);
    }
    return Array.from(ids);
  }

  function reconnect() {
    stream?.close();
    stream = null;
    const ids = runtimeIds();
    if (closed || ids.length === 0) return;
    stream = connections.open(ids);
    stream.addEventListener('message', (event) => {
      const payload = parse(event);
      if (!payload) return;
      // The runtime gives equal requests the same subscription.
      for (const [panelId, entry] of Array.from(entries)) {
        if (entry.runtimeId !== payload.subscriptionId) continue;
        entry.renewals = 0;
        connections.deliver(panelId, payload);
      }
    });
    stream.addEventListener('subscription_ended', (event) => {
      const payload = parse(event);
      if (!payload) return;
      let ended = false;
      for (const [panelId, entry] of Array.from(entries)) {
        if (entry.runtimeId !== payload.subscriptionId) continue;
        entry.runtimeId = null;
        ended = true;
        scheduleRenewal(panelId, entry);
      }
      if (ended) reconnect();
    });
  }

  function scheduleRenewal(panelId: string, entry: Entry) {
    const delay =
      entry.renewals === 0
        ? 0
        : Math.min(MAX_RETRY_MS, 1000 * 2 ** (entry.renewals - 1));
    entry.renewals += 1;
    entry.timer = setTimeout(() => void renew(panelId, entry), delay);
  }

  async function renew(panelId: string, entry: Entry) {
    const outcome = await entry.subscribe();
    if (closed || entries.get(panelId) !== entry) {
      // Unsubscribed meanwhile: do not leave the new one behind.
      if (outcome.ok && !runtimeIds().includes(outcome.subscriptionId)) {
        void connections.remove(outcome.subscriptionId);
      }
      return;
    }
    if (outcome.ok) {
      entry.runtimeId = outcome.subscriptionId;
      reconnect();
    } else if (isFinal(outcome.status)) {
      entries.delete(panelId);
      console.warn('A panel subscription ended:', outcome.error);
    } else {
      scheduleRenewal(panelId, entry);
    }
  }

  return {
    /** Follows a new subscription; the panel keeps using this first ID. */
    add(subscriptionId: string, subscribe: Entry['subscribe']) {
      const existing = entries.get(subscriptionId);
      if (existing) clearTimeout(existing.timer);
      entries.set(subscriptionId, {
        subscribe,
        runtimeId: subscriptionId,
        renewals: 0,
      });
      reconnect();
    },

    async remove(panelId: string): Promise<{ ok: boolean; error?: string }> {
      const entry = entries.get(panelId);
      if (!entry) return { ok: true };
      clearTimeout(entry.timer);
      entries.delete(panelId);
      const { runtimeId } = entry;
      if (!runtimeId || runtimeIds().includes(runtimeId)) return { ok: true };
      reconnect();
      return connections.remove(runtimeId);
    },

    /** Best-effort teardown so the runtime doesn't keep dead subscriptions. */
    close() {
      closed = true;
      const ids = runtimeIds();
      for (const entry of entries.values()) clearTimeout(entry.timer);
      entries.clear();
      reconnect();
      for (const id of ids) void connections.remove(id);
    },
  };
}
