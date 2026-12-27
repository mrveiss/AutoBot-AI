// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// A chat whose messages could not be read says so; the background poll leaves that to its poller (#23996).
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { ChatController } from '../ChatController'
import { useAppStore } from '@/stores/useAppStore'
import { useChatStore } from '@/stores/useChatStore'
import { chatRepository } from '@/models/repositories'

vi.mock('@/models/repositories', () => ({ chatRepository: { getChatMessages: vi.fn() } }))
vi.mock('@/utils/ApiClient', () => ({ default: { invalidateCache: vi.fn() } }))

describe('ChatController.loadChatMessages, when the messages cannot be read', () => {
  const failure = new Error('no answer')
  let id: string

  beforeEach(() => {
    setActivePinia(createPinia())
    id = useChatStore().createNewSession('Chat')
    vi.mocked(chatRepository.getChatMessages).mockReset().mockRejectedValue(failure)
  })

  it('tells the person', async () => {
    const notify = vi.spyOn(useAppStore(), 'setGlobalError')
    await new ChatController().loadChatMessages(id)
    expect(notify).toHaveBeenCalledTimes(1)
  })

  it('hands a failed poll to the poller and shows nothing', async () => {
    const notify = vi.spyOn(useAppStore(), 'setGlobalError')
    await expect(new ChatController().loadChatMessages(id, { background: true })).rejects.toBe(failure)
    expect(notify).not.toHaveBeenCalled()
  })
})
