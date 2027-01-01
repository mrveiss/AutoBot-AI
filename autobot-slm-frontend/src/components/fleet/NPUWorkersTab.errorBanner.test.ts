// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #21849: the banner about the NPU node list goes once a later read of the list succeeds. */

import { describe, it, expect, vi } from 'vitest'
import { reactive } from 'vue'
import { shallowMount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseAlert } from '@autobot/ui'
import en from '@/locales/en.json'

const store = vi.hoisted(() => ({
  nodeList: [] as unknown[],
  npuNodes: [] as unknown[],
  nonNpuNodes: [] as unknown[],
  getNpuStatus: (): unknown => undefined,
  fetchNodes: vi.fn(),
  fetchNpuNodes: vi.fn(),
  fetchNpuLoadBalancing: vi.fn(),
}))
const shared = vi.hoisted(() => ({ store: null as unknown }))

vi.mock('@/stores/fleet', () => ({ useFleetStore: () => shared.store }))

import NPUWorkersTab from './NPUWorkersTab.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

describe('NPUWorkersTab error banner', () => {
  it('is gone after a later good read of the node list', async () => {
    const live = reactive(store)
    shared.store = live
    live.fetchNpuNodes.mockRejectedValueOnce(new Error('down')).mockResolvedValue([])
    const wrapper = shallowMount(NPUWorkersTab, { global: { plugins: [i18n] } })
    await flushPromises()
    expect(wrapper.findComponent(BaseAlert).exists()).toBe(true)

    live.nodeList = [{ node_id: 'a' }]
    await flushPromises()
    expect(wrapper.findComponent(BaseAlert).exists()).toBe(false)
    wrapper.unmount()
  })
})
