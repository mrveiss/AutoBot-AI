// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// A held-back content notice (#17820) is a toast, never a message: a bubble would be saved back and read by
// the model as its own answer.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const { showToast } = vi.hoisted(() => ({ showToast: vi.fn() }))
vi.mock('@/composables/useToast', () => ({ useToast: () => ({ showToast }) }))
vi.mock('@/models/repositories', () => ({ chatRepository: {} }))

import { ChatController } from '../ChatController'
import { useChatStore } from '@/stores/useChatStore'

function stream(frame: Record<string, unknown>) {
  const store = useChatStore()
  store.createNewSession('Chat', 'chat-1')
  const next = new ChatController()['_processStreamLine'](`data: ${JSON.stringify(frame)}`, new Map(), 'held-id')
  return { next, messages: store.sessions[0].messages }
}

const notice = {
  type: 'content_notice',
  id: 'n1',
  content: 'Content from a web page was held back.',
  sender: 'assistant',
  metadata: { code: 'content_withheld', source_kind: 'web', reason: 'flagged' },
}

describe('ChatController content notice frame (#17820)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setActivePinia(createPinia())
  })

  it('toasts, adds no message and leaves the reply being streamed alone', () => {
    const { next, messages } = stream(notice)
    expect(messages).toEqual([])
    expect(next).toBe('held-id')
    expect(showToast).toHaveBeenCalledWith(expect.any(String), 'warning')
  })

  it('still adds a message for a reply frame', () => {
    const store = useChatStore()
    store.createNewSession('Chat', 'chat-1')
    new ChatController()['_processStreamLine'](
      `data: ${JSON.stringify({ type: 'response', id: 'r1', content: 'An answer.' })}`,
      new Map(),
      null,
    )
    expect(store.sessions[0].messages).toHaveLength(1)
    expect(showToast).not.toHaveBeenCalled()
  })
})
