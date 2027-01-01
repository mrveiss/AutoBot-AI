// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #12729: the refresh button draws the shared icon, which spins only while the
// context is being read.

import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const call = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { call } }))

import DesktopContextPanel from '../DesktopContextPanel.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

describe('DesktopContextPanel refresh icon (#12729)', () => {
  it('spins while the context is read and stops when it has arrived', async () => {
    let answer!: (value: unknown) => void
    call.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    const wrapper = mount(DesktopContextPanel, { props: { hostId: 'h1' }, global: { plugins: [i18n] } })
    const icon = () => wrapper.get('.refresh-btn svg.icon')
    await flushPromises()
    expect(icon().classes()).toContain('animate-spin')

    answer({ system: {}, desktop: {}, processes: [], timestamp: '2027-01-01T00:00:00Z' })
    await flushPromises()
    expect(icon().classes()).not.toContain('animate-spin')
    wrapper.unmount()
  })
})
