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
  fetchImpl?: typeof fetch;
  /** The UI server's key; the default credential for the WoTBot call. */
  internalApiKey?: string;
  /** Headers for the WoTBot thread call; default: the internal API key. */
  wotbotHeaders?: Record<string, string>;
}

/**
 * Delete a chat. WoTBot ends the chat's code session along with the thread,
 * so the UI never talks to the code executor (whose network executed code
 * can reach).
 */
export async function cleanupChatResources({
  chatId,
  wotbotUrl,
  fetchImpl = fetch,
  internalApiKey,
  wotbotHeaders,
}: ChatCleanupOptions & { chatId: string }) {
  const failures: Array<string | null> = [];

  if (wotbotUrl) {
    const status = await sendDelete(
      `${wotbotUrl}/threads/${encodeURIComponent(chatId)}`,
      wotbotHeaders ?? buildInternalHeaders(internalApiKey),
      fetchImpl,
    );
    failures.push(cleanupFailure(status, 'WoTBot thread'));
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
