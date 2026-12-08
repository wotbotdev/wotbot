export function buildInternalHeaders(internalApiKey?: string) {
  if (!internalApiKey) {
    return undefined;
  }

  return {
    Authorization: `Bearer ${internalApiKey}`,
  };
}

export interface ChatDeletionCandidate {
  id: string;
  createdAt?: string | null;
  updatedAt?: string | null;
}

export type ChatBatchDeleteRequest =
  | { mode: 'all' }
  | { mode: 'before'; before: string };

export interface ChatCleanupResult {
  chatId: string;
  failures: string[];
}

function getChatDeletionTime(chat: ChatDeletionCandidate) {
  const updatedTime = chat.updatedAt ? Date.parse(chat.updatedAt) : Number.NaN;
  if (Number.isFinite(updatedTime)) {
    return updatedTime;
  }

  const createdTime = chat.createdAt ? Date.parse(chat.createdAt) : Number.NaN;
  return Number.isFinite(createdTime) ? createdTime : null;
}

export function selectChatsForBatchDeletion(
  chats: ChatDeletionCandidate[],
  request: ChatBatchDeleteRequest,
) {
  if (request.mode === 'all') {
    return chats;
  }

  const cutoffTime = Date.parse(request.before);
  if (!Number.isFinite(cutoffTime)) {
    return [];
  }

  return chats.filter((chat) => {
    const chatTime = getChatDeletionTime(chat);
    return chatTime !== null && chatTime <= cutoffTime;
  });
}

async function sendDelete(
  url: string,
  headers: HeadersInit | undefined,
  fetchImpl: typeof fetch,
): Promise<number | null> {
  try {
    const response = await fetchImpl(url, { method: 'DELETE', headers });
    return response.status;
  } catch {
    return null;
  }
}

function cleanupFailure(status: number | null, label: string) {
  if (status === null) {
    return `${label} cleanup failed`;
  }
  return (status >= 200 && status < 300) || status === 404
    ? null
    : `${label} cleanup failed (${status})`;
}

export async function deleteRemoteResource(
  url: string,
  headers: HeadersInit | undefined,
  label: string,
  fetchImpl: typeof fetch = fetch,
) {
  return cleanupFailure(await sendDelete(url, headers, fetchImpl), label);
}

export interface ChatCleanupOptions {
  wotbotUrl?: string;
  executorUrl?: string;
  fetchImpl?: typeof fetch;
  /** The UI server's key; the code executor always gets it. */
  internalApiKey?: string;
  /** Headers for the WoTBot thread call; default: the internal API key. */
  wotbotHeaders?: Record<string, string>;
  /**
   * Clear the code executor session only after the thread itself was deleted.
   * With sign-in on, the thread call is the user's and fails (404) for chats
   * that are not theirs, while the executor trusts the server's key.
   */
  ownChatsOnly?: boolean;
}

export async function cleanupChatResources({
  chatId,
  wotbotUrl,
  executorUrl,
  fetchImpl = fetch,
  internalApiKey,
  wotbotHeaders,
  ownChatsOnly = false,
}: ChatCleanupOptions & { chatId: string }) {
  const failures: Array<string | null> = [];
  let threadDeleted = false;

  if (wotbotUrl) {
    const status = await sendDelete(
      `${wotbotUrl}/threads/${encodeURIComponent(chatId)}`,
      wotbotHeaders ?? buildInternalHeaders(internalApiKey),
      fetchImpl,
    );
    threadDeleted = status !== null && status >= 200 && status < 300;
    failures.push(cleanupFailure(status, 'WoTBot thread'));
  }

  if (executorUrl && (threadDeleted || !ownChatsOnly)) {
    failures.push(
      await deleteRemoteResource(
        `${executorUrl}/sessions/${encodeURIComponent(chatId)}`,
        buildInternalHeaders(internalApiKey),
        'Code executor session',
        fetchImpl,
      ),
    );
  }

  return failures.filter((value): value is string => Boolean(value));
}

export async function cleanupChatResourcesBatch({
  chatIds,
  ...options
}: ChatCleanupOptions & { chatIds: string[] }): Promise<ChatCleanupResult[]> {
  return Promise.all(
    chatIds.map(async (chatId) => ({
      chatId,
      failures: await cleanupChatResources({ chatId, ...options }),
    })),
  );
}
