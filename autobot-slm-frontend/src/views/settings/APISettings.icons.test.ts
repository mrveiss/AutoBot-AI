// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24451: the API settings page draws its icons through the kit's Icon.

import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { ICONS } from '@autobot/ui'
import APISettings from './APISettings.vue'

// A request that never answers, as a plain function: mockReset would empty a vi.fn's answer.
vi.mock('@/utils/ApiClient', () => ({ default: { rawRequest: () => new Promise(() => {}) } }))

describe('APISettings icons (#24451)', () => {
  const page = () => mount(APISettings, { global: { mocks: { $t: (key: string) => key } } })
  const paths = (wrapper: ReturnType<typeof page>) => wrapper.findAll('svg.icon path').map((p) => p.attributes('d'))

  it('shows one refresh and five copy icons from the shared drawings', () => {
    expect(paths(page())).toEqual([ICONS.refresh, ...Array<string>(5).fill(ICONS.copy)])
  })

  it('spins the refresh icon only while the connection is tested', async () => {
    const wrapper = page()
    const refresh = () => wrapper.get('svg.icon')
    expect(refresh().classes()).not.toContain('icon-spin')
    await wrapper.get('button').trigger('click')
    expect(refresh().classes()).toContain('icon-spin')
  })
})
