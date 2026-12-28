// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23189 / #23167: a chat whose backend create returns late, driven through the real controller and store. The
// visible list is the Company OS sidebar's own rule (a positive filter on companyId, useChatSidebarSessions).
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { ChatController } from '../ChatController'
import { useChatStore, type ChatSession } from '@/stores/useChatStore'
import { companySessionKey } from '@/stores/chatSurfaceSession'
import { chatRepository } from '@/models/repositories'
import { navigateTo } from '@/test/utils/navigate'

vi.mock('@/models/repositories', () => ({ chatRepository: { createNewChat: vi.fn(), saveChatMessages: vi.fn() } }))
vi.mock('@/utils/ApiClient', () => ({ default: { invalidateCache: vi.fn() } }))

const CEO = '/llc/companies/c1/ceo-chat'
const meta = { company_id: 'c1', session_kind: 'agent' }
let release: Array<() => void> = []

const visible = () => useChatStore().sessions.filter((s) => String(s.companyId ?? '') === 'c1').map((s) => s.id)
// one deferred backend create per call, in call order; releasing it lets that create return
const deferCreates = () => vi.mocked(chatRepository.createNewChat).mockImplementation(
  () => new Promise<never>((resolve) => { release.push(() => resolve(undefined as never)) }),
)
const start = (isCurrent: () => boolean) => { const c = new ChatController(); return c.createNewSession('CEO', meta, isCurrent) }

beforeEach(() => {
  localStorage.clear()
  release = []
  navigateTo(CEO)
  setActivePinia(createPinia())
  vi.mocked(chatRepository.createNewChat).mockReset()
  deferCreates()
})

describe('a chat started without naming a company (#24031)', () => {
  const sent = () => vi.mocked(chatRepository.createNewChat).mock.calls[0][1]

  it('belongs to the company whose page is open, and is listed there', async () => {
    useChatStore().setActiveChatContext({ company_id: 'c1' })
    const pending = new ChatController().createNewSession() // New chat, a first message, a first file
    release[0]()
    const id = await pending
    expect(sent()).toEqual({ company_id: 'c1' })
    expect(visible()).toEqual([id])
  })

  it('belongs to no company on the personal chat page', async () => {
    navigateTo('/chat')
    const pending = new ChatController().createNewSession()
    release[0]()
    await pending
    expect(sent()).toBeUndefined()
  })
})

it('a CEO chat is marked as one that the list leaves out; an ordinary chat of the company is not (#24031)', async () => {
  const controller = new ChatController()
  const creates = [controller.createNewSession('CEO', meta), controller.createNewSession('Other', { company_id: 'c1' })]
  release.forEach((done) => done())
  const [ceo, other] = await Promise.all(creates)
  const unlisted = (id: string) => useChatStore().sessions.find((s) => s.id === id)?.unlisted
  expect([unlisted(ceo), unlisted(other)]).toEqual([true, undefined])
})

describe('chats that only this browser has (#24031)', () => {
  it('a chat that came from the server is not one of them, though the list lacks it: no second copy', async () => {
    const store = useChatStore()
    vi.mocked(chatRepository.createNewChat).mockReset().mockResolvedValue(undefined as never)
    const message = { id: 'm1', content: 'hello', sender: 'user' as const, timestamp: new Date() }
    store.importSession({ id: 'ceo-c1', title: 'CEO', messages: [message], isActive: false, unlisted: true } as ChatSession)
    store.importSession({ id: 'of-c1', title: 'Company', messages: [message], isActive: false, companyId: 'c1' } as ChatSession)
    store.importSession({ id: 'local', title: 'Local', messages: [message], isActive: false } as ChatSession)
    await new ChatController().pushLocalOnlySessions(new Set())
    expect(vi.mocked(chatRepository.createNewChat).mock.calls.map((c) => c[0])).toEqual(['Local'])
  })
})

describe('a create that returns late (#23189)', () => {
  it('an ordinary departure keeps the late chat as the company saved one and lists it', async () => {
    const store = useChatStore()
    store.setActiveChatContext({ company_id: 'c1' })
    const pending = start(() => true) // nothing newer than this visit exists
    navigateTo('/chat') // the person leaves for /chat
    release[0]()
    const id = await pending
    await flushPromises()
    expect(localStorage.getItem(companySessionKey('c1'))).toBe(id)
    expect(store.currentSessionId).not.toBe(id)
    expect(visible()).toEqual([id])
  })

  it('a same-company re-entry: the late chat is listed but neither selected nor saved over the newer visit', async () => {
    const store = useChatStore()
    store.setActiveChatContext({ company_id: 'c1' })
    let newest = 1
    const first = start(() => newest === 1)
    newest = 2 // left and came back
    const second = start(() => newest === 2)
    release[1]()
    const secondId = await second
    await flushPromises()
    release[0]()
    const firstId = await first
    await flushPromises()
    expect(store.currentSessionId).toBe(secondId)
    expect(localStorage.getItem(companySessionKey('c1'))).toBe(secondId)
    expect(visible().sort()).toEqual([firstId, secondId].sort())
  })

  it('several generation changes: only the newest visit selects, whatever order the creates return', async () => {
    const store = useChatStore()
    store.setActiveChatContext({ company_id: 'c1' })
    let newest = 1
    const creates = [1, 2, 3].map((n) => { newest = n; return start(() => newest === n) })
    release[2]()
    const newestId = await creates[2]
    await flushPromises()
    release[0](); release[1]()
    const ids = await Promise.all(creates)
    await flushPromises()
    expect(store.currentSessionId).toBe(newestId)
    expect(localStorage.getItem(companySessionKey('c1'))).toBe(newestId)
    expect(visible().sort()).toEqual([...ids].sort())
  })
})
