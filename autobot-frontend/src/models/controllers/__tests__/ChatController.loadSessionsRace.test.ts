// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #21997: overlapping session-list loads. The newest load owns the list; a stale response never clears it,
// and `keepOpen` reopens the open chat only when the new list still has it.
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const getChatList = vi.fn()
vi.mock('@/utils/ApiClient', () => ({ default: { invalidateCache: vi.fn() } }))
vi.mock('@/composables/useRequestQueue', () => ({
  requestQueue: { enqueue: vi.fn(({ fn }: { fn: () => unknown }) => fn()) },
}))
vi.mock('@/models/repositories', () => ({
  chatRepository: { getChatList: (...a: unknown[]) => getChatList(...a), getChatMessages: vi.fn() },
}))

import { ChatController } from '../ChatController'
import { useChatStore } from '@/stores/useChatStore'
import { companySessionKey } from '@/stores/chatSurfaceSession'
import { navigateTo } from '@/test/utils/navigate'

const entry = (id: string) => ({ id, title: id, messages: [], isActive: false })
const deferred = <T>() => {
  let resolve!: (v: T) => void
  const promise = new Promise<T>((r) => {
    resolve = r
  })
  return { promise, resolve }
}

describe('the open chat of a company page (#24031)', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    getChatList.mockReset().mockResolvedValue([entry('other')])
    navigateTo('/llc/companies/c1/ceo-chat')
  })
  afterEach(() => navigateTo('/'))

  const openChat = (context: Record<string, unknown>) => {
    const store = useChatStore()
    store.setActiveChatContext(context)
    store.importSession(entry('ceo-c1'))
    store.currentSessionId = 'ceo-c1'
    return store
  }

  it('stays open and saved when the list is loaded again, which never holds a CEO chat', async () => {
    const store = openChat({ company_id: 'c1' })
    await new ChatController().loadChatSessions()
    expect(store.currentSession?.id).toBe('ceo-c1')
    expect(store.sessions.map((s) => s.id).sort()).toEqual(['ceo-c1', 'other'])
    expect(localStorage.getItem(companySessionKey('c1'))).toBe('ceo-c1')
  })

  it('closes on the personal chat page when the list no longer has it, as before', async () => {
    navigateTo('/chat')
    const store = openChat({})
    await new ChatController().loadChatSessions()
    expect(store.currentSessionId).toBeNull()
    expect(store.sessions.map((s) => s.id)).toEqual(['other'])
  })
})

describe('loadChatSessions sequencing (#21997)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    getChatList.mockReset()
  })

  it('drops a first load that resolves after the second, before it clears or imports', async () => {
    const first = deferred<ReturnType<typeof entry>[]>()
    getChatList.mockReturnValueOnce(first.promise).mockResolvedValueOnce([entry('new-company')])
    const controller = new ChatController()
    const store = useChatStore()
    const stale = controller.loadChatSessions()
    await controller.loadChatSessions()
    first.resolve([entry('old-company')])
    await stale
    expect(store.sessions.map((s) => s.id)).toEqual(['new-company'])
  })

  it('reopens the open chat only when the reloaded list still has it', async () => {
    const controller = new ChatController()
    const store = useChatStore()
    store.importSession({ ...entry('keep'), messages: [] })
    store.currentSessionId = 'keep'
    vi.spyOn(controller, 'switchToSession').mockResolvedValue(undefined)
    getChatList.mockResolvedValueOnce([entry('keep'), entry('other')])
    await controller.loadChatSessions(true)
    expect(controller.switchToSession).toHaveBeenCalledWith('keep')
    getChatList.mockResolvedValueOnce([entry('other')])
    store.currentSessionId = 'keep'
    vi.mocked(controller.switchToSession).mockClear()
    await controller.loadChatSessions(true)
    expect(controller.switchToSession).not.toHaveBeenCalled()
  })

  it('discards a list requested under the previous company and reloads for the current one (#16905)', async () => {
    const first = deferred<ReturnType<typeof entry>[]>()
    getChatList.mockReturnValueOnce(first.promise).mockResolvedValueOnce([entry('company-b')])
    const controller = new ChatController()
    const store = useChatStore()
    store.setActiveChatContext({ company_id: 'a' })
    const pending = controller.loadChatSessions()
    store.setActiveChatContext({ company_id: 'b' })
    first.resolve([entry('company-a')])
    await pending
    expect(getChatList.mock.calls.map((c) => c[0])).toEqual(['a', 'b'])
    expect(store.sessions.map((x) => x.id)).toEqual(['company-b'])
  })
})
