// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23167: the open chat is kept per surface (personal /chat, one key per company CEO chat); the old shared
// `autobot-chat-store` value moves to the personal key once and is dropped from the shared blob.
import { navigateTo } from '@/test/utils/navigate'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useChatStore } from '../useChatStore'
import {
  PERSONAL_SESSION_KEY,
  chatStoreSerializer,
  closeOpenChatIfCompanyTagged,
  companySessionKey,
  currentSurfaceKey,
  initialCurrentSessionId,
  migrateLegacyCurrentSession,
  readSurfaceSession,
  writeSurfaceSession,
} from '../chatSurfaceSession'

const go = (path: string) => navigateTo(path)

beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
  go('/chat')
})

describe('surface keys', () => {
  it('/chat and every other page use the personal key; a CEO chat uses its company key', () => {
    expect(currentSurfaceKey('/chat')).toBe(PERSONAL_SESSION_KEY)
    expect(currentSurfaceKey('/llc/dashboard')).toBe(PERSONAL_SESSION_KEY)
    expect(currentSurfaceKey('/llc/companies/c1/ceo-chat')).toBe(companySessionKey('c1'))
    expect(currentSurfaceKey('/llc/companies/c2/ceo-chat')).not.toBe(companySessionKey('c1'))
  })
})

describe('migration of the old shared key', () => {
  const legacy = (id: unknown) => localStorage.setItem('autobot-chat-store', JSON.stringify({ currentSessionId: id, sidebarCollapsed: true }))

  it('moves the old open chat to the personal key once and drops it from the shared blob', () => {
    legacy('old-chat')
    expect(initialCurrentSessionId()).toBe('old-chat')
    expect(readSurfaceSession(PERSONAL_SESSION_KEY)).toBe('old-chat')
    expect(JSON.parse(localStorage.getItem('autobot-chat-store')!)).toEqual({ sidebarCollapsed: true })
  })

  it('keeps an already-migrated personal chat, and never gives the old chat to a CEO chat', () => {
    localStorage.setItem(PERSONAL_SESSION_KEY, 'newer')
    legacy('old-chat')
    migrateLegacyCurrentSession()
    expect(readSurfaceSession(PERSONAL_SESSION_KEY)).toBe('newer')
    go('/llc/companies/c1/ceo-chat')
    localStorage.removeItem('autobot-chat-store')
    expect(initialCurrentSessionId()).toBeNull()
  })

  it('does nothing without a legacy value', () => {
    expect(initialCurrentSessionId()).toBeNull()
    expect(localStorage.getItem('autobot-chat-store')).toBeNull()
  })

  it('the deserializer never restores an open chat from the shared blob', () => {
    const parsed = chatStoreSerializer.deserialize(JSON.stringify({ currentSessionId: 'x', sessions: [] }))
    expect(parsed).not.toHaveProperty('currentSessionId')
  })
})

describe('the chat list kept in the browser', () => {
  it('still knows after a page reload whose chat it is and that no list holds it (#24031)', () => {
    const ceo = { id: 'ceo', title: 'CEO', messages: [{ id: 'm' }], companyId: 'c1', unlisted: true }
    const { sessions } = chatStoreSerializer.deserialize(chatStoreSerializer.serialize({ sessions: [ceo] }))
    expect(sessions[0]).toMatchObject({ id: 'ceo', messages: [], companyId: 'c1', unlisted: true })
  })
})

describe('the store writes the open chat under the surface it is on', () => {
  it('personal chat -> personal key; CEO chat -> that company key; the keys do not mix', () => {
    const store = useChatStore()
    store.currentSessionId = 'personal-1'
    go('/llc/companies/c1/ceo-chat')
    store.currentSessionId = 'ceo-c1'
    go('/llc/companies/c2/ceo-chat')
    store.currentSessionId = 'ceo-c2'
    expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBe('personal-1')
    expect(localStorage.getItem(companySessionKey('c1'))).toBe('ceo-c1')
    expect(localStorage.getItem(companySessionKey('c2'))).toBe('ceo-c2')
  })

  it('closing the chat clears that surface key; a new store starts from the surface key', () => {
    const store = useChatStore()
    store.currentSessionId = 'p'
    store.currentSessionId = null
    expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBeNull()
    localStorage.setItem(PERSONAL_SESSION_KEY, 'restored')
    setActivePinia(createPinia())
    expect(useChatStore().currentSessionId).toBe('restored')
    go('/llc/companies/c1/ceo-chat')
    setActivePinia(createPinia())
    expect(useChatStore().currentSessionId).toBeNull()
  })
})

describe('closeOpenChatIfCompanyTagged (#23167)', () => {
  const listed = [{ id: 'mine' }, { id: 'ceo', companyId: 'c1' }, { id: 'snake', company_id: 'c1' }]

  it('closes a migrated/restored open chat the loaded /chat list says carries a company', () => {
    ;['ceo', 'snake'].forEach((id) => {
      const store = { currentSessionId: id as string | null }
      closeOpenChatIfCompanyTagged(store, listed)
      expect(store.currentSessionId).toBeNull()
    })
  })

  it('keeps a personal chat, an unlisted chat and a chat on a CEO-chat surface', () => {
    const personal = { currentSessionId: 'mine' as string | null }
    closeOpenChatIfCompanyTagged(personal, listed)
    expect(personal.currentSessionId).toBe('mine')
    const unlisted = { currentSessionId: 'new' as string | null }
    closeOpenChatIfCompanyTagged(unlisted, listed)
    expect(unlisted.currentSessionId).toBe('new')
    go('/llc/companies/c1/ceo-chat')
    const ceo = { currentSessionId: 'ceo' as string | null }
    closeOpenChatIfCompanyTagged(ceo, listed)
    expect(ceo.currentSessionId).toBe('ceo')
  })

  it('clears the persisted personal key through the store when the migrated id is a company chat', () => {
    localStorage.setItem('autobot-chat-store', JSON.stringify({ currentSessionId: 'ceo' }))
    const store = useChatStore()
    expect(store.currentSessionId).toBe('ceo')
    closeOpenChatIfCompanyTagged(store, listed)
    expect(store.currentSessionId).toBeNull()
    expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBeNull()
  })
})

describe('a failed storage access is not an empty slot (#23167)', () => {
  afterEach(() => vi.restoreAllMocks())

  it('readSurfaceSession throws on a failed read, and returns null only for a missing key', () => {
    expect(readSurfaceSession(PERSONAL_SESSION_KEY)).toBeNull()
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('denied') })
    expect(() => readSurfaceSession(PERSONAL_SESSION_KEY)).toThrow('denied')
  })

  it('the store starts unselected (and does not throw) when the remembered chat cannot be read', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('denied') })
    expect(initialCurrentSessionId()).toBeNull()
  })

  it('writeSurfaceSession reports a refused write', () => {
    expect(writeSurfaceSession(PERSONAL_SESSION_KEY, 'x')).toBe(true)
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota') })
    expect(writeSurfaceSession(PERSONAL_SESSION_KEY, 'y')).toBe(false)
  })

  it('keeps the legacy copy when the personal key could not be written, and moves it on the next load', () => {
    localStorage.setItem('autobot-chat-store', JSON.stringify({ currentSessionId: 'old-chat', sidebarCollapsed: true }))
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota') })
    migrateLegacyCurrentSession()
    expect(JSON.parse(localStorage.getItem('autobot-chat-store')!).currentSessionId).toBe('old-chat')
    expect(readSurfaceSession(PERSONAL_SESSION_KEY)).toBeNull()
    setItem.mockRestore()
    migrateLegacyCurrentSession()
    expect(readSurfaceSession(PERSONAL_SESSION_KEY)).toBe('old-chat')
    expect(JSON.parse(localStorage.getItem('autobot-chat-store')!)).toEqual({ sidebarCollapsed: true })
  })
})

describe('a session created after the page moved on stays with the surface that asked (#23167)', () => {
  const row = (store: ReturnType<typeof useChatStore>) => store.sessions.find((x) => x.id === 'late')

  it('is not selected, and is remembered under the originating surface only', () => {
    const store = useChatStore()
    store.currentSessionId = 'personal-1'
    const origin = companySessionKey('c1')
    navigateTo('/chat') // the user left the CEO chat while the backend was creating its session
    store.createNewSession('CEO', 'late', origin)
    expect(store.currentSessionId).toBe('personal-1')
    expect(row(store)?.isActive).toBe(false)
    expect(localStorage.getItem(origin)).toBe('late')
    expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBe('personal-1')
  })

  it('is selected as before when the page is still the surface that asked', () => {
    const store = useChatStore()
    store.createNewSession('Mine', 'late', PERSONAL_SESSION_KEY)
    expect(store.currentSessionId).toBe('late')
    expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBe('late')
  })
})
