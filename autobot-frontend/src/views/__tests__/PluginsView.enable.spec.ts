// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #18015: a disabled package that is not loaded offers Enable instead of a Load the server refuses.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { ref } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const api = vi.hoisted(() => ({
  discoverPlugins: vi.fn(),
  loadPlugin: vi.fn(),
  unloadPlugin: vi.fn(),
  enablePlugin: vi.fn(),
  getCapabilities: vi.fn(),
  showToast: vi.fn(),
}))
const state = vi.hoisted(() => ({ discovered: [] as unknown[], loaded: [] as unknown[] }))

vi.mock('vue-router', () => ({ useRoute: () => ({ path: '/plugins' }) }))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast: api.showToast }) }))
vi.mock('@/composables/usePlugins', () => ({
  usePlugins: () => ({
    plugins: ref(state.loaded),
    discovered: ref(state.discovered),
    loading: ref(false),
    error: ref(null),
    listPlugins: vi.fn().mockResolvedValue(undefined),
    reloadPlugin: vi.fn(),
    disablePlugin: vi.fn(),
    getPluginConfig: vi.fn(),
    updatePluginConfig: vi.fn(),
    ...api,
  }),
}))

import PluginsView from '../PluginsView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const manifest = (enabled?: boolean | null) => ({
  name: 'pkg',
  version: '1.0.0',
  display_name: 'Pkg',
  description: '',
  author: 'a',
  dependencies: [],
  hooks: [],
  ...(enabled === undefined ? {} : { enabled }),
})

async function show(tab: 'discover' | 'installed' = 'discover') {
  const wrapper = mount(PluginsView, {
    global: {
      plugins: [i18n],
      stubs: { 'router-link': true, 'router-view': true, PluginInstallModal: true, BaseModal: true },
    },
  })
  await flushPromises()
  if (tab === 'discover') {
    await wrapper.findAll('.tab-btn').find((b) => b.text().includes(en.views.plugins.discover))!.trigger('click')
    await flushPromises()
  }
  const button = (text: string) => wrapper.findAll('.card-actions button').find((b) => b.text() === text)
  return { wrapper, button }
}

beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset())
  api.enablePlugin.mockResolvedValue(true)
  api.getCapabilities.mockResolvedValue(null)
  state.discovered = []
  state.loaded = []
})

describe('PluginsView available packages (#18015)', () => {
  it('a disabled package says so and offers Enable, not Load', async () => {
    state.discovered = [manifest(false)]
    const { wrapper, button } = await show()
    expect(wrapper.get('.status-badge').text()).toBe(en.admin.mcpServers.statusDisabled)
    expect(button(en.views.plugins.install.install)).toBeUndefined()
    await button(en.views.plugins.enable)!.trigger('click')
    await flushPromises()
    expect(api.enablePlugin).toHaveBeenCalledWith('pkg')
    expect(api.discoverPlugins).toHaveBeenCalledTimes(1)
    expect(api.loadPlugin).not.toHaveBeenCalled()
  })

  it('a failed enable does not rediscover, which would clear its error', async () => {
    state.discovered = [manifest(false)]
    api.enablePlugin.mockResolvedValue(false)
    const { button } = await show()
    await button(en.views.plugins.enable)!.trigger('click')
    await flushPromises()
    expect(api.discoverPlugins).not.toHaveBeenCalled()
  })

  it.each([true, null, undefined])('offers Load when enabled is %s', async (enabled) => {
    state.discovered = [manifest(enabled)]
    const { button } = await show()
    expect(button(en.views.plugins.enable)).toBeUndefined()
    expect(button(en.views.plugins.install.install)).toBeDefined()
  })

  it('a failed load does not rediscover either', async () => {
    state.discovered = [manifest(true)]
    api.loadPlugin.mockResolvedValue(false)
    const { button } = await show()
    await button(en.views.plugins.install.install)!.trigger('click')
    await flushPromises()
    expect(api.loadPlugin).toHaveBeenCalledWith('pkg')
    expect(api.discoverPlugins).not.toHaveBeenCalled()
  })

  it.each([
    ['Package unloaded and disabled', 1],
    ['', 0],
  ])('shows the server message after unload only when there is one: %j', async (message, toasts) => {
    state.loaded = [{ ...manifest(), status: 'enabled' }]
    api.unloadPlugin.mockResolvedValue(message)
    const { wrapper } = await show('installed')
    await wrapper.get('.action-unload').trigger('click')
    await flushPromises()
    expect(api.showToast).toHaveBeenCalledTimes(toasts)
    expect(api.discoverPlugins).toHaveBeenCalled()
  })
})
