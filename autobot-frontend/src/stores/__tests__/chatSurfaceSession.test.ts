// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23167: the open chat is kept per surface (personal /chat, one key per company CEO chat); the old shared
// `autobot-chat-store` value moves to the personal key once and is dropped from the shared blob.
import { beforeEach, describe, expect, it } from 'vitest'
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
} from '../chatSurfaceSession'

const go = (path: string) => window.history.pushState({}, '', path)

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
