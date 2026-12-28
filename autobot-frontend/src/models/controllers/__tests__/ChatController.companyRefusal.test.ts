// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #23167: a 403 on a chat the active company's list no longer holds is the company refusal. The chat is
// closed with an i18n message, the send is not retried and it REJECTS (a failed send, never a sent-looking one); a 403 on a chat the list still holds is not it.
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import { ChatController } from '../ChatController'
import { CompanyRefusalHandled } from '../companyRefusal'
import { dropGoneChat } from '../loadedSessions'
import { useChatStore } from '@/stores/useChatStore'
import { useAppStore } from '@/stores/useAppStore'
import { chatRepository } from '@/models/repositories'
import i18n from '@/i18n'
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
    // the app loads its locale lazily (#12342); load English so the message under test is the real text
    i18n.global.setLocaleMessage('en', en as never)
    i18n.global.locale.value = 'en'
    setActivePinia(createPinia())
    vi.mocked(chatRepository.sendMessage).mockReset().mockRejectedValue(forbidden())
    vi.mocked(chatRepository.getChatList).mockReset()
    vi.mocked(chatRepository.getChatMessages).mockReset().mockResolvedValue([])
  })

  it('a refused send FAILS: the chat is closed, the person is told once, the message is failed, nothing retries', async () => {
    const store = useChatStore()
    const id = store.createNewSession('Other company')
    vi.mocked(chatRepository.getChatList).mockResolvedValue([])
    const notify = vi.spyOn(useAppStore(), 'setGlobalError')
    const failed = vi.spyOn(store, 'updateMessage')
    const controller = new ChatController()

    // rejected, so the composer's catch restores the draft and attachments instead of reading a sent message
    await expect(controller.sendMessage('hello')).rejects.toBeInstanceOf(CompanyRefusalHandled)

    expect(chatRepository.sendMessage).toHaveBeenCalledTimes(1)
    expect(failed).toHaveBeenCalledWith(expect.any(String), { status: 'error' }, id)
    expect(store.currentSessionId).toBeNull()
    expect(store.sessions.some((s) => s.id === id)).toBe(false)
    expect(notify).toHaveBeenCalledTimes(1) // the refusal message only, not a second generic one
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

  it.each([
    ['refuses it: closed, not retried', forbidden(), true],
    ['has it: the 403 was about something else, and the chat stays open', null, false],
    ['cannot say: the chat stays open', new Error('network down'), false],
  ])('asks for a chat that no list holds, and the server %s (#24031)', async (_name, answer, closed) => {
    const store = useChatStore()
    store.importSession({ id: 'ceo', title: 'CEO', messages: [], isActive: false, unlisted: true })
    store.currentSessionId = 'ceo'
    vi.mocked(chatRepository.getChatList).mockResolvedValue([])
    if (answer) vi.mocked(chatRepository.getChatMessages).mockRejectedValue(answer)
    const controller = new ChatController()
    ;(controller as unknown as { retryDelay: number }).retryDelay = 0

    await expect(controller.sendMessage('hello')).rejects.toBeDefined()

    expect(store.currentSessionId).toBe(closed ? null : 'ceo')
    if (closed) expect(chatRepository.sendMessage).toHaveBeenCalledTimes(1)
  })

  it('leaves the chat alone that was opened while the server was asked (#24031)', () => {
    const store = useChatStore()
    store.importSession({ id: 'ceo', title: 'CEO', messages: [], isActive: false, unlisted: true })
    store.currentSessionId = 'mine' // the saved chat of another page, not in this list
    dropGoneChat(store, 'ceo')
    expect([store.currentSessionId, store.sessions]).toEqual(['mine', []])
  })

  it('lets go of a chat that is gone before it asks for the list, so a list that fails cannot keep it (#24031)', async () => {
    const store = useChatStore()
    store.importSession({ id: 'ceo', title: 'CEO', messages: [], isActive: false, unlisted: true })
    store.currentSessionId = 'ceo'
    vi.mocked(chatRepository.getChatMessages).mockRejectedValue(forbidden())
    const heldWhenAsked: string[][] = []
    vi.mocked(chatRepository.getChatList).mockImplementation(async () => {
      heldWhenAsked.push(store.sessions.map((s) => s.id))
      throw new Error('network down')
    })

    await expect(new ChatController().sendMessage('hello')).rejects.toBeInstanceOf(CompanyRefusalHandled)

    expect(heldWhenAsked).toEqual([[]])
    expect([store.currentSessionId, store.sessions]).toEqual([null, []])
  })
})
