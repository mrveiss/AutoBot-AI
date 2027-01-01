// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24451: a settings page waits with the kit's BaseSpinner, not with a drawing of its own.

import { describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseSpinner } from '@autobot/ui'
import en from '@/locales/en.json'
import NotificationsSettings from './NotificationsSettings.vue'

const api = vi.hoisted(() => ({ listSettings: vi.fn() }))
vi.mock('@/utils/slmSettingsApi', async (original) => ({
  ...(await original<typeof import('@/utils/slmSettingsApi')>()),
  listSettings: api.listSettings,
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })

async function page(load: Promise<unknown>) {
  api.listSettings.mockReturnValue(load)
  const wrapper = mount(NotificationsSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('NotificationsSettings spinner (#24451)', () => {
  it('shows a large BaseSpinner while the settings load', async () => {
    const wrapper = await page(new Promise(() => {}))
    expect(wrapper.getComponent(BaseSpinner).classes()).toContain('aui-spinner--lg')
    expect(wrapper.get('[role="status"]').text()).toBe(en.settings.admin.configDefaultsSettings.loading)
    expect(wrapper.find('svg').exists()).toBe(false)
  })

  it('shows none once they are read', async () => {
    const wrapper = await page(Promise.resolve([]))
    expect(wrapper.findComponent(BaseSpinner).exists()).toBe(false)
  })
})
