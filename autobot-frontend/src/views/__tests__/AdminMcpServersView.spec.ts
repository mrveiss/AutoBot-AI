// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #22217: the page has a tab for the servers that AutoBot connects to and one for the tokens of its own clients.

import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const { get } = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { get } }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get }) }))

import AdminMcpServersView from '../AdminMcpServersView.vue'

const L = en.admin.mcpServers
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

describe('AdminMcpServersView.vue', () => {
  it('opens on the servers and reads the tokens only when their tab is opened', async () => {
    get.mockImplementation(async (path: string) => (path === '/api/mcp/tokens' ? { tokens: [], count: 0 } : { servers: [] }))
    const wrapper = mount(AdminMcpServersView, { global: { plugins: [i18n], stubs: { teleport: true } } })
    await flushPromises()
    expect(wrapper.text()).toContain(L.empty)
    expect(wrapper.text()).toContain(L.newServer)
    expect(get).not.toHaveBeenCalledWith('/api/mcp/tokens')

    await wrapper.findAll('[role="tab"]')[1].trigger('click')
    await flushPromises()
    expect(get).toHaveBeenCalledWith('/api/mcp/tokens')
    expect(wrapper.text()).toContain(L.tokens.empty)
    expect(wrapper.text()).not.toContain(L.newServer) // it belongs to the other tab
    wrapper.unmount()
  })
})
