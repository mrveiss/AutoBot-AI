// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The two singleton `/ws/live` services reopen under a newly selected company (#21997). */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { useUserStore } from '@/stores/useUserStore'
import { useLlcCompanyStore } from '@/stores/useLlcCompanyStore'
import { MockWebSocket } from '../../test/mocks/websocket-mock'
import { noteSurfaceChange } from '@/utils/orgContext'
import { navigateTo } from '@/test/utils/navigate'

const COMPANY = '11111111-1111-4111-8111-111111111111'
const TOKEN = ['fixture', 'not-a-real', 'value'].join('.')

describe.each([
  ['LiveEventService', '@/services/LiveEventService', '_autobotLiveEventInitialized'],
  ['GlobalWebSocketService', '@/services/GlobalWebSocketService', '_autobotWebSocketInitialized'],
])('%s company switch (#21997)', (_name, path, flag) => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.resetModules()
    delete (window as unknown as Record<string, unknown>)[flag]
    setActivePinia(createPinia())
    navigateTo('/llc/dashboard') // company_id rides a socket only on the Company OS surface (#23167)
    useUserStore().authState.token = TOKEN
    MockWebSocket.mockImplementation()
    MockWebSocket.clearInstances()
  })

  afterEach(() => {
    MockWebSocket.restoreImplementation()
    MockWebSocket.clearInstances()
    vi.useRealTimers()
    navigateTo('/')
  })

  it('reconnects with the new company_id in the URL', async () => {
    await import(/* @vite-ignore */ path)
    await vi.advanceTimersByTimeAsync(1500)
    const before = MockWebSocket.getAllInstances().length
    expect(before).toBeGreaterThan(0)
    expect(MockWebSocket.getLatestInstance()!.url).not.toContain('company_id')

    await vi.dynamicImportSettled()
    useLlcCompanyStore().selectedCompanyId = COMPANY
    await nextTick()
    await vi.advanceTimersByTimeAsync(2500)

    expect(MockWebSocket.getAllInstances().length).toBeGreaterThan(before)
    expect(MockWebSocket.getLatestInstance()!.url).toContain(`company_id=${COMPANY}`)
  })

  it('a surface change mid-handshake closes the abandoned socket and the replacement keeps the company', async () => {
    await import(/* @vite-ignore */ path)
    // step to the moment the singleton's own auto-connect has created its socket, still CONNECTING
    for (let i = 0; i < 3000 && MockWebSocket.getAllInstances().length === 0; i++) await vi.advanceTimersByTimeAsync(1)
    expect(MockWebSocket.getAllInstances()).toHaveLength(1)
    const abandoned = MockWebSocket.getLatestInstance()!
    expect(abandoned.readyState).toBe(MockWebSocket.CONNECTING)
    expect(abandoned.url).not.toContain('company_id')

    await vi.dynamicImportSettled() // the switch watcher is registered
    useLlcCompanyStore().selectedCompanyId = COMPANY // not on a company surface yet: nothing changes
    navigateTo('/llc/companies/c1/ceo-chat')
    noteSurfaceChange() // what the router does on navigation
    await nextTick()
    expect(abandoned.close).toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(2500)
    expect(MockWebSocket.getAllInstances()).toHaveLength(2)
    const replacement = MockWebSocket.getLatestInstance()!
    expect(replacement.url).toContain(`company_id=${COMPANY}`)
    replacement.close.mockClear()
    await vi.advanceTimersByTimeAsync(6000) // the abandoned attempt's connect deadline has passed
    expect(replacement.close).not.toHaveBeenCalled()
    expect(MockWebSocket.getAllInstances()).toHaveLength(2)
  })
})
