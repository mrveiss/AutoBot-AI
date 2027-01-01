// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #17815, #17814, #17813: the screens that came from the main app are in the settings navigation and admin only.

import { describe, it, expect, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'

const push = vi.hoisted(() => vi.fn())
vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => ({ path: '/settings/general' }),
  useRouter: () => ({ push, replace: vi.fn() }),
}))

import SettingsView from './SettingsView.vue'
import router from '@/router'

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const MOVED = [
  [en.settings.nav.mcpServers, '/settings/admin/mcp-servers'],
  [en.settings.nav.pricing, '/settings/admin/pricing'],
  [en.settings.nav.sandbox, '/settings/admin/sandbox'],
  [en.settings.nav.featureFlags, '/settings/admin/feature-flags'],
  [en.settings.nav.schedulers, '/settings/admin/schedulers'],
  [en.settings.nav.telegram, '/settings/admin/telegram'],
  [en.settings.nav.desktopConnection, '/settings/admin/desktop-connection'],
  [en.settings.nav.providerKeys, '/settings/admin/provider-keys'],
]

describe('the screens moved from the main app', () => {
  it.each(MOVED)('%s has a settings tab that opens %s', async (label, path) => {
    const wrapper = mount(SettingsView, { global: { plugins: [i18n], stubs: { RouterView: true } } })
    await flushPromises()
    const tab = wrapper.findAll('[role="tab"]').find((button) => button.text() === label)
    expect(tab, label).toBeDefined()
    await tab?.trigger('click')
    expect(push).toHaveBeenCalledWith(path)
  })

  it.each(MOVED)('%s is a route that requires an administrator', (_label, path) => {
    const { matched, meta } = router.resolve(path)
    expect(matched.at(-1)?.path).toBe(path)
    expect(meta.admin).toBe(true)
  })
})
