// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24051: what a new chat list may not end: an approval that waits, an answer that runs, and the messages of both.
// Real controller and store; only the requests are stand-ins.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { ChatController } from '../ChatController'
import { useAppStore } from '@/stores/useAppStore'
import { useChatStore, type ChatSession } from '@/stores/useChatStore'
import { chatRepository } from '@/models/repositories'

vi.mock('@/utils/ApiClient', () => ({ default: { invalidateCache: vi.fn() } }))
vi.mock('@/composables/useRequestQueue', () => ({
  requestQueue: { enqueue: ({ fn }: { fn: () => unknown }) => fn() },
}))
vi.mock('@/models/repositories', () => ({
  chatRepository: {
    getChatList: vi.fn(), getChatMessages: vi.fn(), createNewChat: vi.fn(), deleteChat: vi.fn(), sendMessage: vi.fn(),
  },
}))

const repo = vi.mocked(chatRepository)
const row = (id: string) => ({ id, title: id, messages: [], isActive: false }) as unknown as ChatSession
const withMessage = (id: string) => {
  const message = { id: `${id}-1`, content: `in ${id}`, sender: 'user' as const, timestamp: new Date() }
  return { ...row(id), messages: [message] } as ChatSession
}
const texts = (id: string) => useChatStore().sessions.find((s) => s.id === id)?.messages.map((m) => m.content)

let controller: ChatController

beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
  controller = new ChatController()
  repo.getChatMessages.mockResolvedValue([])
  repo.getChatList.mockResolvedValue([row('a'), row('b')] as never)
  const store = useChatStore()
  ;['a', 'b', 'gone'].forEach((id) => store.importSession(withMessage(id)))
  store.currentSessionId = 'a'
})

describe('a refresh of the chat list', () => {
  it('keeps the waiting approval, with its messages, of every chat that is still listed', async () => {
    const store = useChatStore()
    ;['a', 'b', 'gone'].forEach((id) => store.setPendingApproval(true, id))
    await controller.loadChatSessions(true)
    expect(['a', 'b', 'gone'].map(store.isPendingApproval)).toEqual([true, true, false])
    expect([store.currentSessionId, store.hasPendingApproval]).toEqual(['a', true])
    expect([texts('a'), texts('b'), texts('gone')]).toEqual([['in a'], ['in b'], undefined])
    expect(store.sessions).toHaveLength(2)
  })

  it('keeps a running answer, with its messages', async () => {
    const store = useChatStore()
    await controller.withActiveStream('a', async () => {
      await controller.loadChatSessions(true)
      expect([store.currentSessionId, store.isTyping, texts('a')]).toEqual(['a', true, ['in a']])
    })
    expect(store.isTyping).toBe(false)
  })

  it("puts the chats in the server's order, also when one of them stayed because it waits", async () => {
    const store = useChatStore()
    store.importSession(withMessage('c'))
    repo.getChatList.mockResolvedValue([row('a'), row('b'), row('c')] as never)
    store.setPendingApproval(true, 'b')
    await controller.loadChatSessions(true)
    expect(store.sessions.map((s) => s.id)).toEqual(['a', 'b', 'c'])
  })

  it('leaves the preview of a running answer on the screen', async () => {
    const store = useChatStore()
    await controller.withActiveStream('a', async () => {
      store.setTyping(true)
      store.setStreamingPreview('so far')
      await controller.loadChatSessions(true)
      expect([store.isTyping, store.streamingPreview]).toEqual([true, 'so far'])
    })
  })

  it('leaves the indicator while the first chat is still being made', async () => {
    const store = useChatStore()
    store.sessions = []
    store.currentSessionId = null
    repo.createNewChat.mockReturnValue(new Promise(() => {}) as never)
    void controller.sendMessage('hello')
    await controller.loadChatSessions()
    expect([store.currentSessionId, store.isTyping]).toEqual([null, true])
  })

  it('still loads the messages of the open chat again when nothing waits there', async () => {
    await controller.loadChatSessions(true)
    expect(repo.getChatMessages).toHaveBeenCalledWith('a')
    expect(texts('b')).toEqual([]) // loaded when it is opened
  })
})

describe('the first load of the list', () => {
  /** What the chat page does with the list it asked for when it opened. */
  const listArrives = () => {
    const store = useChatStore()
    const before = store.isTyping
    store.syncSessionsWithBackend([row('a'), row('b')])
    expect(store.isTyping).toBe(before) // the store doesn't know which answers run
    controller.syncTyping(store.currentSessionId ?? undefined)
  }
  const sending = () => {
    let answer!: () => void
    const reply = new Promise((resolve) => { answer = () => resolve({ type: 'json', data: {} }) })
    repo.sendMessage.mockReturnValue(reply as never)
    return { sent: controller.sendMessage('hello'), answer }
  }

  it('leaves the indicator of a message whose answer has not started', async () => {
    const store = useChatStore()
    const { sent, answer } = sending()
    await flushPromises()
    listArrives()
    expect(store.isTyping).toBe(true)
    answer()
    await sent
    expect(store.isTyping).toBe(false)
  })

  it('leaves it also when the message is the first of a chat that is still being made', async () => {
    const store = useChatStore()
    store.currentSessionId = null
    let made!: () => void
    repo.createNewChat.mockReturnValue(new Promise((resolve) => { made = () => resolve(undefined as never) }) as never)
    const { sent, answer } = sending()
    listArrives()
    expect(store.isTyping).toBe(true)
    made()
    await flushPromises()
    expect(repo.sendMessage).toHaveBeenCalled()
    expect(store.isTyping).toBe(true)
    answer()
    await sent
  })

  it('leaves it also when an answer in another chat ends before the new chat is made', async () => {
    const store = useChatStore()
    const first = sending()
    await flushPromises()
    store.currentSessionId = null
    repo.createNewChat.mockReturnValue(new Promise(() => {}) as never)
    void controller.sendMessage('the first of a new chat')
    first.answer()
    await first.sent
    listArrives()
    expect([store.currentSessionId, store.isTyping]).toEqual([null, true])
  })

  it('ends an indicator that no answer stands behind', () => {
    const store = useChatStore()
    store.setTyping(true)
    listArrives()
    expect(store.isTyping).toBe(false)
  })
})

describe('deleting a chat', () => {
  it('loads the messages of the chat that opens in its place', async () => {
    await controller.deleteChatSession('a')
    expect(useChatStore().currentSessionId).toBe('b')
    expect(repo.getChatMessages).toHaveBeenCalledWith('b')
  })

  it('says nothing when that chat is gone too, as when several are deleted', async () => {
    const shown = vi.spyOn(useAppStore(), 'setGlobalError')
    repo.getChatMessages.mockRejectedValue(Object.assign(new Error('gone'), { status: 404 }))
    await controller.deleteChatSession('a')
    await flushPromises()
    expect(repo.getChatMessages).toHaveBeenCalledWith('b')
    expect(shown).not.toHaveBeenCalled()
  })

  it('does not put the history of that chat over an answer that began while it was loading', async () => {
    let arrive!: () => void
    const older = [1, 2].map((n) => ({ id: `old-${n}`, content: `old ${n}`, sender: 'user', timestamp: new Date() }))
    repo.getChatMessages.mockReturnValue(new Promise((resolve) => { arrive = () => resolve(older as never) }) as never)
    await controller.deleteChatSession('a')
    await controller.withActiveStream('b', async () => {
      arrive()
      await flushPromises()
      expect(texts('b')).toEqual(['in b'])
    })
  })

  it('leaves the indicator of the open chat when another one is deleted', async () => {
    const store = useChatStore()
    store.setTyping(true)
    await controller.deleteChatSession('b')
    expect([store.currentSessionId, store.isTyping]).toEqual(['a', true])
    expect(repo.getChatMessages).not.toHaveBeenCalled()
  })
})
