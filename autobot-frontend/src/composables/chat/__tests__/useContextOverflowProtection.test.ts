// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Context overflow summary on the chat page (#23911): the reply is read from its envelope, only stored
// message ids are sent, and no message leaves the session that the save paths send to the server.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { effectScope, nextTick, ref, computed } from 'vue'
import { flushPromises } from '@vue/test-utils'
import { setActivePinia, createPinia } from 'pinia'
import type { ChatMessage } from '@/types/api'

// hoisted: module-level loggers are created while the imports below run
const { post, logError } = vi.hoisted(() => ({ post: vi.fn(), logError: vi.fn() }))
const usagePercent = ref(0)

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ post }) }))
vi.mock('../useContextWindow', () => ({ useContextWindow: () => ({ usagePercent }) }))
vi.mock('@/utils/debugUtils', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/utils/debugUtils')>()),
  createLogger: () => ({ debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: logError }),
}))
vi.mock('@/models/repositories', () => ({
  chatRepository: { createNewChat: vi.fn(), saveChatMessages: vi.fn() },
}))

import { addContextSummary, useContextOverflowProtection } from '../useContextOverflowProtection'
import { useChatStore } from '@/stores/useChatStore'
import { ChatController } from '@/models/controllers/ChatController'
import { chatRepository } from '@/models/repositories'

function message(id: string, extra: Partial<ChatMessage> = {}): ChatMessage {
  return { id, content: id, sender: 'user', timestamp: new Date(), ...extra }
}

const history = (): ChatMessage[] => [
  message('sys', { sender: 'system', message_id: 'stored-sys' }),
  message('a', { message_id: 'stored-a' }),
  message('local-b', { status: 'sent' }), // added on this page: the server holds it under another id
  message('c', { sender: 'assistant', message_id: 'stored-c' }),
  message('d', { message_id: 'stored-d' }),
  message('e', { message_id: 'stored-e' }),
  message('f', { message_id: 'stored-f' }),
]

const okReply = {
  success: true,
  data: { summary: 'What was said.', original_message_count: 3, summary_token_count: 7, timestamp: '2026-12-26T10:00:00Z' },
}

async function summarize() {
  const store = useChatStore()
  const id = store.createNewSession('Long chat', 'chat-1')
  store.sessions[0].messages = history()
  const scope = effectScope()
  scope.run(() =>
    useContextOverflowProtection({
      sessionId: ref(id),
      messages: computed(() => store.currentSession?.messages ?? []),
      modelName: ref('model'),
      onSummarize: (summary, sessionId) =>
        addContextSummary(store.sessions.find((s) => s.id === sessionId), summary),
    }),
  )
  usagePercent.value = 90
  await nextTick()
  await flushPromises()
  return { store, scope }
}

describe('useContextOverflowProtection', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setActivePinia(createPinia())
    usagePercent.value = 0
    post.mockResolvedValue(okReply)
  })

  it('sends the stored ids of non-system messages only', async () => {
    const { scope } = await summarize()
    // the oldest three non-system messages are a, local-b and c
    expect(post).toHaveBeenCalledWith('/api/chat/summarize', {
      session_id: 'chat-1',
      message_ids: ['stored-a', 'stored-c'],
      target_length: 500,
    })
    scope.stop()
  })

  it('reads the summary from the reply envelope', async () => {
    const { store, scope } = await summarize()
    const [summary] = store.sessions[0].messages
    expect(summary.content).toBe('What was said.')
    expect(summary.timestamp).toBe('2026-12-26T10:00:00Z')
    expect(summary.metadata).toMatchObject({ is_summary: true, original_message_count: 3, summary_token_count: 7 })
    scope.stop()
  })

  it.each([
    ['an empty summary', { success: true, data: { summary: '  ' } }],
    ['no data', { success: false }],
    ['a summary outside data', { summary: 'What was said.' }],
  ])('changes nothing and logs an error for %s', async (_name, reply) => {
    post.mockResolvedValue(reply)
    const { store, scope } = await summarize()
    expect(store.sessions[0].messages.map((m) => m.id)).toEqual(history().map((m) => m.id))
    expect(logError).toHaveBeenCalled()
    scope.stop()
  })

  it('changes nothing when the request fails', async () => {
    post.mockRejectedValue(new Error('500'))
    const { store, scope } = await summarize()
    expect(store.sessions[0].messages.map((m) => m.id)).toEqual(history().map((m) => m.id))
    expect(logError).toHaveBeenCalled()
    scope.stop()
  })

  it('keeps every message in what a session save sends', async () => {
    const { scope } = await summarize()
    await new ChatController().pushLocalOnlySessions(new Set())
    const saved = vi.mocked(chatRepository.saveChatMessages).mock.calls[0][0].messages
    expect(saved.slice(1).map((m) => m.id)).toEqual(history().map((m) => m.id))
    scope.stop()
  })

  it('does not summarise the same chat again while it holds a summary', async () => {
    const { scope } = await summarize()
    usagePercent.value = 95
    await nextTick()
    await flushPromises()
    expect(post).toHaveBeenCalledTimes(1)
    scope.stop()
  })
})
