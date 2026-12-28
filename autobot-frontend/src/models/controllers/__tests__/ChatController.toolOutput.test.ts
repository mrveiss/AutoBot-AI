// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #23512: a streamed `command_output` keeps its tool-output identity through ingestion, so the compact view applies.
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

vi.mock('@/utils/ApiClient', () => ({ default: { invalidateCache: vi.fn() } }))
vi.mock('@/composables/useRequestQueue', () => ({
  requestQueue: { enqueue: vi.fn(({ fn }: { fn: () => unknown }) => fn()) }
}))
vi.mock('@/models/repositories', async () => {
  const mod = await import('../../repositories/ChatRepository')
  return { chatRepository: new mod.ChatRepository() }
})

import { ChatController } from '../ChatController'
import { useChatStore } from '@/stores/useChatStore'
import { isToolOutputMessage } from '@/utils/compactToolOutput'

function responseOf(frames: Record<string, unknown>[]): Response {
  const bytes = new TextEncoder().encode(frames.map((f) => `data: ${JSON.stringify(f)}\n`).join(''))
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      c.enqueue(bytes)
      c.close()
    }
  })
  return { body } as unknown as Response
}

describe('streamed tool output (#23512)', () => {
  let chat: ChatController
  let store: ReturnType<typeof useChatStore>

  beforeEach(() => {
    setActivePinia(createPinia())
    chat = new ChatController()
    store = useChatStore()
    store.createNewSession('A')
  })

  it('a command_output frame is stored as tool output', async () => {
    const out = { type: 'command_output', content: 'Web search results', metadata: { message_id: 't1' } }
    await chat.handleStreamingResponse(responseOf([out]))
    const message = store.currentSession!.messages.find((m) => m.content === 'Web search results')!
    expect(message.metadata?.source_type).toBe('command_output')
    expect(isToolOutputMessage(message)).toBe(true)
  })

  it('an ordinary response is not tool output', async () => {
    const reply = { type: 'response', content: 'Hello', metadata: { message_id: 'r1' } }
    await chat.handleStreamingResponse(responseOf([reply]))
    const message = store.currentSession!.messages.find((m) => m.content === 'Hello')!
    expect(isToolOutputMessage(message)).toBe(false)
  })
})
