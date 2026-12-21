import type { ThreadMessageLike } from '@assistant-ui/react';

import {
  artifactKey,
  normalizeRunCodeResult,
  type RunCodeArtifact,
} from '@/components/wotbot/chat-tool-call-model';
import {
  enrichArtifactForPinning,
  normalizeWebInterfaceResult,
  type WebInterfaceArtifact,
} from '@/components/wotbot/chat-tool-calls/web-interface-model';

export type DisplayWebArtifact = WebInterfaceArtifact & { kind: 'web' };
export type DisplayArtifact = RunCodeArtifact | DisplayWebArtifact;

export type ConversationArtifact = {
  artifact: DisplayArtifact;
  messageId: string;
};

/** Collect the displayed conversation, keeping each output's original message. */
export function conversationArtifacts(
  messages: readonly ThreadMessageLike[],
): ConversationArtifact[] {
  const entries: ConversationArtifact[] = [];
  const seen = new Set<string>();
  for (const message of messages) {
    if (
      message.role !== 'assistant' ||
      !message.id ||
      typeof message.content === 'string'
    ) {
      continue;
    }
    for (const part of message.content) {
      if (
        part.type !== 'tool-call' ||
        part.result === undefined ||
        part.isError
      )
        continue;
      let artifacts: DisplayArtifact[] = [];
      if (part.toolName === 'run_code') {
        const result = normalizeRunCodeResult(part.result);
        if (!result.error) artifacts = result.artifacts ?? [];
      } else if (part.toolName === 'create_web_interface') {
        const result = normalizeWebInterfaceResult(part.result);
        if (result.artifact && !result.error) {
          artifacts = [
            {
              ...enrichArtifactForPinning(result.artifact, part.args),
              kind: 'web',
            },
          ];
        }
      }
      // Only original tool calls are indexed; synthetic display parts repeat them.
      for (const artifact of artifacts) {
        const key = artifactKey(artifact);
        if (seen.has(key)) continue;
        seen.add(key);
        entries.push({ artifact, messageId: message.id });
      }
    }
  }
  return entries.reverse();
}
