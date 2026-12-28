// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The terminal store has no built-in hosts: its list is what the backend lets this person see (#16258).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const { loadTerminalHosts } = vi.hoisted(() => ({ loadTerminalHosts: vi.fn() }))
vi.mock('@/composables/useHostSelection', () => ({ useHostSelection: () => ({ loadTerminalHosts }) }))

import { getAvailableHosts, loadAvailableHosts, useTerminalStore } from '../useTerminalStore'

const host = { id: 'h1', name: 'Build box', ip: 'build.example.com', port: 22, description: 'SSH' }

beforeEach(() => {
  setActivePinia(createPinia())
  loadTerminalHosts.mockReset()
})

describe('terminal hosts (#16258)', () => {
  it('is empty, with nothing selected, when the backend gives no hosts', async () => {
    loadTerminalHosts.mockResolvedValue([])
    await loadAvailableHosts()
    const store = useTerminalStore()

    expect(getAvailableHosts()).toEqual([])
    expect(store.selectedHost).toBeNull()
  })

  it('lists and selects what the backend returns', async () => {
    loadTerminalHosts.mockResolvedValue([host])
    const store = useTerminalStore()
    await vi.waitFor(() => expect(store.selectedHost).toEqual(host))

    expect(getAvailableHosts()).toEqual([host])
  })
})
