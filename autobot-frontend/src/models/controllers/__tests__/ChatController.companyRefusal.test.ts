// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #23167: a 403 on a chat the active company's list no longer holds is the company refusal. The chat is
// closed with an i18n message and the send is not retried; a 403 on a chat the list still holds is not it.
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import { ChatController } from '../ChatController'
import { useChatStore } from '@/stores/useChatStore'
import { useAppStore } from '@/stores/useAppStore'
import { chatRepository } from '@/models/repositories'
import en from '@/i18n/locales/en.json'

vi.mock('@/models/repositories', () => ({
  chatRepository: { sendMessage: vi.fn(), getChatList: vi.fn(), getChatMessages: vi.fn() },
}))
vi.mock('@/utils/ApiClient', () => ({ default: { invalidateCache: vi.fn() } }))
vi.mock('@/composables/useRequestQueue', () => ({
  requestQueue: { enqueue: vi.fn(({ fn }: { fn: () => unknown }) => fn()) },
}))

const forbidden = () => Object.assign(new Error('Forbidden'), { status: 403 })

describe('ChatController company refusal - #23167', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.mocked(chatRepository.sendMessage).mockReset().mockRejectedValue(forbidden())
    vi.mocked(chatRepository.getChatList).mockReset()
    vi.mocked(chatRepository.getChatMessages).mockReset().mockResolvedValue([])
  })

  it('closes a chat missing from the company list, says so, and does not retry', async () => {
    const store = useChatStore()
    const id = store.createNewSession('Other company')
    vi.mocked(chatRepository.getChatList).mockResolvedValue([])
    const notify = vi.spyOn(useAppStore(), 'setGlobalError')
    const controller = new ChatController()

    await controller.sendMessage('hello')

    expect(chatRepository.sendMessage).toHaveBeenCalledTimes(1)
    expect(store.currentSessionId).toBeNull()
    expect(store.sessions.some((s) => s.id === id)).toBe(false)
    expect(notify).toHaveBeenCalledWith(en.chat.errors.otherCompany)
  })

  it('does not treat a 403 on a chat the company list still holds as a company refusal', async () => {
    const store = useChatStore()
    const id = store.createNewSession('Same company')
    vi.mocked(chatRepository.getChatList).mockResolvedValue([{ id, title: 'Same company', messages: [] }] as never)
    const notify = vi.spyOn(useAppStore(), 'setGlobalError')
    const controller = new ChatController()
    ;(controller as unknown as { retryDelay: number }).retryDelay = 0 // the ordinary retry path, without the wait

    await expect(controller.sendMessage('hello')).rejects.toBeDefined()

    expect(notify).not.toHaveBeenCalledWith(en.chat.errors.otherCompany)
  })
})
