// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #24603: an `error` frame no longer overwrites text the person already read.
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

type Internals = {
  _processStreamLine(line: string, ids: Map<string, string>, fallback: string | null): string | null
  flushStreamUpdate(): void
}

function feed(...frames: Record<string, unknown>[]) {
  const controller = new ChatController() as unknown as Internals
  const ids = new Map<string, string>()
  let last: string | null = null
  for (const frame of frames) last = controller._processStreamLine(`data: ${JSON.stringify(frame)}`, ids, last)
  controller.flushStreamUpdate()
  return useChatStore().currentMessages
}

describe('ChatController error frame (#24603)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    useChatStore().createNewSession()
  })

  it('keeps the streamed text and shows the error in its own bubble', () => {
    const messages = feed({ type: 'response', content: 'Half', metadata: {} }, { type: 'error', content: 'It broke' })
    expect(messages.map(m => m.content)).toEqual(['Half', expect.stringContaining('It broke')])
    expect(messages[1].status).toBe('error')
  })

  it('adds no further bubble for a second error frame', () => {
    const error = { type: 'error', content: 'It broke' }
    expect(feed({ type: 'response', content: 'Half', metadata: {} }, error, error)).toHaveLength(2)
    useChatStore().createNewSession()
    expect(feed(error, error)).toHaveLength(1)
  })

  it('uses one bubble when nothing was streamed', () => {
    const messages = feed({ type: 'error', content: 'It broke' })
    expect(messages).toHaveLength(1)
    expect(messages[0].status).toBe('error')
  })
})
