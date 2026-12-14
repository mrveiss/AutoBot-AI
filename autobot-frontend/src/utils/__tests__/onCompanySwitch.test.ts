// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { navigateTo } from '@/test/utils/navigate'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { onCompanySwitch } from '@/utils/companyScopedSocket'
import { noteSurfaceChange } from '@/utils/orgContext'
import { useLlcCompanyStore } from '@/stores/useLlcCompanyStore'

const COMPANY = '11111111-1111-4111-8111-111111111111'

describe('onCompanySwitch (#21997)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    navigateTo('/llc/dashboard') // the Company OS surface: the selection is what a socket URL carries there (#23167)
  })

  it('runs the reconnect when the selected company changes, not before', async () => {
    const reconnect = vi.fn()
    onCompanySwitch(reconnect)
    await vi.dynamicImportSettled()
    await nextTick()
    expect(reconnect).not.toHaveBeenCalled()

    useLlcCompanyStore().selectedCompanyId = COMPANY
    await nextTick()
    expect(reconnect).toHaveBeenCalledTimes(1)
  })

  it('stops reacting once the returned handle is called', async () => {
    const reconnect = vi.fn()
    onCompanySwitch(reconnect)()
    await vi.dynamicImportSettled()
    useLlcCompanyStore().selectedCompanyId = COMPANY
    await nextTick()
    expect(reconnect).not.toHaveBeenCalled()
  })

  it('reconnects when an SPA move crosses between the Company OS surface and /chat (#23167)', async () => {
    const reconnect = vi.fn()
    onCompanySwitch(reconnect)
    await vi.dynamicImportSettled()
    await nextTick()
    useLlcCompanyStore().selectedCompanyId = COMPANY
    await nextTick()
    reconnect.mockClear()

    navigateTo('/chat') // the URL carries no company on /chat now
    noteSurfaceChange()
    await nextTick()
    expect(reconnect).toHaveBeenCalledTimes(1)

    navigateTo('/llc/goals') // and names it again on Company OS
    noteSurfaceChange()
    await nextTick()
    expect(reconnect).toHaveBeenCalledTimes(2)

    navigateTo('/llc/org-chart') // same effective company: nothing to reopen
    noteSurfaceChange()
    await nextTick()
    expect(reconnect).toHaveBeenCalledTimes(2)
  })
})
