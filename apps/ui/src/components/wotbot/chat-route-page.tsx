'use client';

import { useCallback } from 'react';
import { useRouter } from 'next/navigation';

import { createChat } from '@/components/wotbot/chat-route/chat-api';
import { ChatIndexPage } from '@/components/wotbot/chat-route/chat-index-page';
import { FullChatExperience } from '@/components/wotbot/chat-route/full-chat-experience';
import {
  DISABLED_REASONING_EFFORT_CONFIG,
  type ReasoningEffortConfig,
} from '@/lib/reasoning-effort';

export { ChatIndexPage };

export function ChatRoutePage({
  chatId,
  reasoningEffortConfig = DISABLED_REASONING_EFFORT_CONFIG,
}: {
  chatId: string;
  reasoningEffortConfig?: ReasoningEffortConfig;
}) {
  const router = useRouter();

  const handleNewChat = useCallback(async () => {
    try {
      const chat = await createChat();
      router.push(`/chat/${chat.id}`);
      return chat;
    } catch (error) {
      console.error('Failed to create chat', error);
      return null;
    }
  }, [router]);

  return (
    <FullChatExperience
      chatId={chatId}
      handleNewChat={handleNewChat}
      reasoningEffortConfig={reasoningEffortConfig}
    />
  );
}
