// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23189: a create that a later visit to the same surface superseded is listed but neither opened nor saved.
import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useChatStore } from '../useChatStore'
import { companySessionKey, currentSurfaceKey } from '../chatSurfaceSession'
import { navigateTo } from '@/test/utils/navigate'

beforeEach(() => {
  localStorage.clear()
  navigateTo('/llc/companies/c1/ceo-chat')
  setActivePinia(createPinia())
})

describe('createNewSession with a superseded visit (#23189)', () => {
  it('keeps the newer visit open chat and saved slot', () => {
    const store = useChatStore()
    const surface = currentSurfaceKey()
    store.createNewSession('second', 'second-id', surface) // the second visit's create returned first
    localStorage.setItem(companySessionKey('c1'), 'second-id')
    store.createNewSession('first', 'first-id', surface, true) // the first visit's create returns late
    expect(store.currentSessionId).toBe('second-id')
    expect(localStorage.getItem(companySessionKey('c1'))).toBe('second-id')
    expect(store.sessions.find((s) => s.id === 'first-id')?.isActive).toBe(false)
  })

  it('still opens a create that nothing superseded', () => {
    const store = useChatStore()
    store.createNewSession('only', 'only-id', currentSurfaceKey(), false)
    expect(store.currentSessionId).toBe('only-id')
  })
})
