'use client';

import { AssistantRuntimeProvider } from '@assistant-ui/react';
import { MessageSquarePlus } from 'lucide-react';
import { useCallback, useMemo, useState } from 'react';

import { AppSidebar } from '@/components/chat-sidebar';
import {
  ThreadErrorNotice,
  WotbotThread,
} from '@/components/wotbot/assistant/thread';
import {
  useThreadHistory,
  useWotbotRuntime,
} from '@/components/wotbot/assistant/use-wotbot-runtime';
import { useChatInterruptPrompt } from '@/components/wotbot/assistant/use-chat-interrupt-prompt';
import { ReasoningEffortSelect } from '@/components/wotbot/chat-route/reasoning-effort-select';
import { WelcomeScreen } from '@/components/wotbot/welcome-screen';
import { SiteHeader } from '@/components/site-header';
import { Button } from '@/components/ui/button';
import { SidebarInset, SidebarProvider } from '@/components/ui/sidebar';
import { type ChatSummary } from '@/lib/chat-list-cache';
import type { ThreadHistory } from '@/components/wotbot/assistant/use-wotbot-runtime';
import type { ReasoningEffortConfig } from '@/lib/reasoning-effort';

/** Owns the stream for one thread. */
function ChatStream({
  chatId,
  initialValues,
  onLevelChange,
  onThreadUpdated,
  reasoningEffort,
  reasoningEffortConfig,
}: {
  chatId: string;
  initialValues: ThreadHistory['values'];
  onLevelChange: (level: string | null) => void;
  onThreadUpdated: () => void;
  reasoningEffort: string | undefined;
  reasoningEffortConfig: ReasoningEffortConfig;
}) {
  const {
    isRecovering,
    rerunConfirmation,
    retryRecovery,
    runError,
    runtime,
    stream,
  } = useWotbotRuntime({
    threadId: chatId,
    initialValues,
    reasoningEffort,
    onThreadUpdated,
  });
  const pendingSlot = useChatInterruptPrompt(stream);

  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <WotbotThread
        pendingSlot={pendingSlot}
        actionSlot={
          <ReasoningEffortSelect
            config={reasoningEffortConfig}
            onLevelChange={onLevelChange}
            value={reasoningEffort}
          />
        }
        className="wotbot-chat flex-1"
        emptyState={<WelcomeScreen historyLoaded />}
        error={runError}
        isRetrying={isRecovering}
        onRetry={() => void retryRecovery()}
        placeholder={
          pendingSlot
            ? 'Answer the request above to continue...'
            : 'Ask about your Things, data, or automations...'
        }
        rerunConfirmation={rerunConfirmation}
      />
    </AssistantRuntimeProvider>
  );
}

/** Waits for history before mounting the stream, which latches it at mount. */
function ChatSurface(streamProps: {
  chatId: string;
  onLevelChange: (level: string | null) => void;
  onThreadUpdated: () => void;
  reasoningEffort: string | undefined;
  reasoningEffortConfig: ReasoningEffortConfig;
}) {
  const history = useThreadHistory(streamProps.chatId);

  if (!history.loaded) {
    return <WelcomeScreen historyLoaded={false} />;
  }
  if (history.error) {
    return (
      <div className="grid min-h-0 flex-1 place-items-center px-3">
        <ThreadErrorNotice
          className="w-full max-w-xl"
          message={history.error}
          onRetry={history.reload}
        />
      </div>
    );
  }

  return <ChatStream {...streamProps} initialValues={history.values} />;
}

export function FullChatExperience({
  chatId,
  handleNewChat,
  reasoningEffortConfig,
}: {
  chatId: string;
  handleNewChat: () => Promise<ChatSummary | null>;
  reasoningEffortConfig: ReasoningEffortConfig;
}) {
  const [sidebarRefreshToken, setSidebarRefreshToken] = useState(0);
  // Owned here, not in ChatStream, so the level survives the stream remounting.
  const [reasoningEffort, setReasoningEffort] = useState<string | undefined>();

  const handleSidebarRefresh = useCallback(() => {
    setSidebarRefreshToken((current) => current + 1);
  }, []);
  const handleLevelChange = useCallback((level: string | null) => {
    setReasoningEffort(level ?? undefined);
  }, []);

  const breadcrumbs = useMemo(() => [{ label: 'Chat', href: '/chat' }], []);

  return (
    <SidebarProvider className="relative h-dvh overflow-hidden text-foreground">
      <AppSidebar
        activeChatId={chatId}
        onNewChat={handleNewChat}
        refreshToken={sidebarRefreshToken}
      />

      <SidebarInset>
        <SiteHeader breadcrumbs={breadcrumbs}>
          <Button
            className="md:hidden"
            onClick={() => void handleNewChat()}
            size="sm"
            type="button"
            variant="outline"
          >
            <MessageSquarePlus className="size-4" />
            <span>New chat</span>
          </Button>
        </SiteHeader>

        <div className="flex min-h-0 flex-1 flex-col p-3 md:p-4">
          <ChatSurface
            key={chatId}
            chatId={chatId}
            onLevelChange={handleLevelChange}
            onThreadUpdated={handleSidebarRefresh}
            reasoningEffort={reasoningEffort}
            reasoningEffortConfig={reasoningEffortConfig}
          />
        </div>
      </SidebarInset>
    </SidebarProvider>
  );
}
