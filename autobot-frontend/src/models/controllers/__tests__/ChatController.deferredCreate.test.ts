// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23189 / #23167: a chat whose backend create returns late, driven through the real controller and store. The
// visible list is the Company OS sidebar's own rule (a positive filter on companyId, useChatSidebarSessions).
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { ChatController } from '../ChatController'
import { useChatStore } from '@/stores/useChatStore'
import { companySessionKey } from '@/stores/chatSurfaceSession'
import { chatRepository } from '@/models/repositories'
import { navigateTo } from '@/test/utils/navigate'

vi.mock('@/models/repositories', () => ({ chatRepository: { createNewChat: vi.fn() } }))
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
