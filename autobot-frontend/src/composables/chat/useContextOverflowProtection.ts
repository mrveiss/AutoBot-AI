// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { watch, ref, computed } from 'vue'
import type { Ref, ComputedRef } from 'vue'
import type { ChatMessage } from '@/types/api'
import type { components } from '@/types/generated/api'
import { useContextWindow, type ContextWindowState } from './useContextWindow'
import { createLogger } from '@/utils/debugUtils'
import { useApiClient } from '@/plugins/api'
import { isContextSummary } from '@/utils/contextSummary'
import { isNoticeType } from '@/utils/attachmentNotice'

const logger = createLogger('useContextOverflowProtection')

type SummarizeRequest = components['schemas']['ConversationSummarizeRequest']
/** The route's envelope; its `data` is an untyped dict in the schema, so each field is checked (#23911). */
type SummarizeReply = components['schemas']['DataResponse_Dict_str__Any__']

/**
 * The `onSummarize` of the chat page (#23911): adds the summary to the chat it was made for, open or not,
 * and removes nothing. The list is what a session save sends and an export downloads.
 */
export function addContextSummary(store: { sessions: Array<{ id: string; messages: ChatMessage[] }> }) {
  return (summary: ChatMessage, sessionId: string): void => {
    const session = store.sessions.find(s => s.id === sessionId)
    const covered = summary.metadata?.summarized_message_ids
    // A chat cleared while the request ran holds none of the summarised messages: its summary is not wanted
    if (!session || !Array.isArray(covered)) return
    if (!session.messages.some(m => covered.includes(m.message_id))) return
    session.messages = [summary, ...session.messages]
  }
}

export interface ContextOverflowProtectionOptions {
  sessionId: Ref<string | null> | ComputedRef<string | null>
  messages: Ref<ChatMessage[]>
  modelName: Ref<string> | ComputedRef<string>
  enabled?: Ref<boolean> | ComputedRef<boolean>
  warningThreshold?: number // Default: 80%
  summarizationThreshold?: number // Default: 85%
  targetSummaryLength?: number // Default: 500 tokens
  /** `sessionId` is the chat the summary was made for, which may no longer be the open one. */
  onSummarize?: (summary: ChatMessage, sessionId: string) => void
}

export interface ContextOverflowProtectionState {
  isProtectionActive: ComputedRef<boolean>
  isSummarizing: Ref<boolean>
  lastSummarizedAt: Ref<Date | null>
  summarizedMessageCount: Ref<number>
  contextWindowState: ContextWindowState
}

/**
 * Context overflow protection composable (GH#9043)
 *
 * Automatically summarizes early conversation history when approaching
 * the model's context window limit. The history itself is kept: the model's
 * context is built by the backend from the stored messages (#23911).
 *
 * @example
 * ```ts
 * const { isProtectionActive, isSummarizing, contextWindowState } =
 *   useContextOverflowProtection({
 *     sessionId: computed(() => currentSession.value?.id ?? null),
 *     messages: computed(() => currentSession.value?.messages ?? []),
 *     modelName: computed(() => settings.value.model),
 *     onSummarize: addContextSummary(useChatStore()),
 *   })
 * ```
 */
export function useContextOverflowProtection(
  options: ContextOverflowProtectionOptions,
): ContextOverflowProtectionState {
  const api = useApiClient()

  // State
  const isSummarizing = ref(false)
  const lastSummarizedAt = ref<Date | null>(null)
  const summarizedMessageCount = ref(0)

  // Get context window state from useContextWindow
  const contextWindowState = useContextWindow(options.messages, options.modelName)

  // Configuration
  const warningThreshold = options.warningThreshold ?? 80
  const summarizationThreshold = options.summarizationThreshold ?? 85
  const targetSummaryLength = options.targetSummaryLength ?? 500
  const enabled = options.enabled ?? ref(true)

  // Computed
  const isProtectionActive = computed(() => {
    return (
      enabled.value &&
      contextWindowState.usagePercent.value >= warningThreshold &&
      !isSummarizing.value
    )
  })

  /**
   * Summarize the earliest messages to free up context window space
   */
  async function summarizeEarliestMessages(): Promise<void> {
    const sessionId = options.sessionId.value
    if (!sessionId) {
      logger.warn('Cannot summarize: no session ID')
      return
    }

    const messages = options.messages.value
    if (messages.length < 5) {
      logger.info('Too few messages to summarize (need at least 5)')
      return
    }

    // #23911: the summarised messages stay, so usage does not drop; one summary per loaded chat
    if (messages.some(isContextSummary)) return

    isSummarizing.value = true

    try {
      // Determine how many messages to summarize
      // Target: reduce context usage to ~50% to give room for new messages
      const currentUsage = contextWindowState.usagePercent.value
      const targetUsage = 50
      const usageReduction = currentUsage - targetUsage

      // Estimate: reduce by removing the oldest ~40% of messages
      const messagesToSummarizeCount = Math.max(
        3,
        Math.floor(messages.length * (usageReduction / 100))
      )

      // Get the oldest messages (excluding system messages)
      const oldestMessages = messages
        .filter(msg => msg.sender !== 'system' && !isNoticeType(msg.type)) // #17820: a notice is not history
        .slice(0, messagesToSummarizeCount)

      if (oldestMessages.length === 0) {
        logger.warn('No user/assistant messages to summarize')
        return
      }

      // Only `message_id` names the stored message: a streamed reply carries it and a loaded
      // history gets it from the stored id. A local `id` matches nothing on the server.
      const messageIds = oldestMessages
        .map(msg => msg.message_id)
        .filter((id): id is string => !!id)

      if (messageIds.length === 0) {
        logger.warn('No message IDs found for summarization')
        return
      }

      logger.info(
        'Summarizing %d messages (context at %d%%, targeting %d%%)',
        messageIds.length,
        currentUsage,
        targetUsage
      )

      // Call backend summarization endpoint
      const request: SummarizeRequest = {
        session_id: sessionId,
        message_ids: messageIds,
        target_length: targetSummaryLength,
      }
      const reply = await api.post<SummarizeReply>('/api/chat/summarize', request)
      const data = reply?.data
      const summary = typeof data?.summary === 'string' ? data.summary.trim() : ''
      if (!summary) {
        logger.error('Summarize reply has no summary; the chat is left as it is')
        return
      }
      const originalCount = typeof data?.original_message_count === 'number' ? data.original_message_count : 0
      const tokenCount = typeof data?.summary_token_count === 'number' ? data.summary_token_count : undefined

      // Create summary message: ChatMessageContent titles it, so the content is the summary alone
      const summaryMessage: ChatMessage = {
        id: `summary_${Date.now()}`,
        sender: 'system',
        role: 'system',
        content: summary,
        timestamp: typeof data?.timestamp === 'string' ? data.timestamp : new Date(),
        metadata: {
          is_summary: true,
          original_message_count: originalCount,
          summary_token_count: tokenCount,
          summarized_message_ids: messageIds,
        },
      }

      // Update state
      lastSummarizedAt.value = new Date()
      summarizedMessageCount.value += originalCount

      logger.info(
        'Summary complete: %d messages → %d tokens',
        originalCount,
        tokenCount ?? 0
      )

      // Hand the summary to the caller, for the chat it was made from
      if (options.onSummarize) {
        options.onSummarize(summaryMessage, sessionId)
      }

    } catch (error) {
      logger.error('Failed to summarize messages:', error)
      throw error
    } finally {
      isSummarizing.value = false
    }
  }

  // Watch for context overflow and trigger summarization
  watch(
    () => contextWindowState.usagePercent.value,
    (usagePercent) => {
      if (
        enabled.value &&
        usagePercent >= summarizationThreshold &&
        !isSummarizing.value
      ) {
        logger.warn(
          'Context window at %d%% (threshold: %d%%) — triggering auto-summarization',
          usagePercent,
          summarizationThreshold
        )
        summarizeEarliestMessages().catch((error) => {
          logger.error('Auto-summarization failed:', error)
        })
      }
    },
    { immediate: false }
  )

  return {
    isProtectionActive,
    isSummarizing,
    lastSummarizedAt,
    summarizedMessageCount,
    contextWindowState,
  }
}
