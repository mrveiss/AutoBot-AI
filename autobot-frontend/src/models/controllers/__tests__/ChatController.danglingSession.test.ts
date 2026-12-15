// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #23167: /chat shows personal chats only, so a restored open-chat id can name a chat the list lacks (a company
// chat). A send then creates a new chat instead of being dropped with "no current session".
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import { ChatController } from '../ChatController'
import { useChatStore } from '@/stores/useChatStore'
import { chatRepository } from '@/models/repositories'

vi.mock('@/models/repositories', () => ({
  chatRepository: { sendMessage: vi.fn(), createNewChat: vi.fn() },
}))
vi.mock('@/utils/ApiClient', () => ({ default: { invalidateCache: vi.fn() } }))
vi.mock('@/composables/useRequestQueue', () => ({
  requestQueue: { enqueue: vi.fn(({ fn }: { fn: () => unknown }) => fn()) },
}))

const userMessages = (store: ReturnType<typeof useChatStore>, id: string) =>
  store.sessions.find((s) => s.id === id)?.messages.filter((m) => m.sender === 'user').map((m) => m.content)

describe('ChatController send with a restored chat the list lacks - #23167', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.mocked(chatRepository.sendMessage).mockReset().mockResolvedValue({ type: 'json', data: {} })
    vi.mocked(chatRepository.createNewChat).mockReset().mockResolvedValue(undefined as never)
  })

  it('creates a chat and sends into it instead of dropping the message', async () => {
    const store = useChatStore()
    store.currentSessionId = 'restored-company-chat'
    await new ChatController().sendMessage('hello')
    expect(chatRepository.createNewChat).toHaveBeenCalledTimes(1)
    const created = store.currentSessionId!
    expect(created).not.toBe('restored-company-chat')
    expect(userMessages(store, created)).toEqual(['hello'])
    expect(vi.mocked(chatRepository.sendMessage).mock.calls[0][1]).toBe(created)
  })

  it('a listed open chat is reused, no chat is created', async () => {
    const store = useChatStore()
    const open = store.createNewSession('Personal')
    await new ChatController().sendMessage('hi')
    expect(chatRepository.createNewChat).not.toHaveBeenCalled()
    expect(userMessages(store, open)).toEqual(['hi'])
  })
})
