// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #21933: a stored setting named after something every object inherits is not a field of any settings page.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import BackendSettings from './BackendSettings.vue'
import GeneralSettings from './GeneralSettings.vue'
import MonitoringSettings from './MonitoringSettings.vue'
import NotificationsSettings from './NotificationsSettings.vue'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const row = (key: string, value: string) => ({ id: 1, key, value, value_type: 'string', updated_at: '', version: 'v1' })
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

const INHERITED = ['constructor', '__proto__', 'toString']

enableAutoUnmount(afterEach)

describe('settings pages take only their own fields from the stored settings (#21933)', () => {
  beforeEach(() => {
    sessionStorage.clear()
    localStorage.clear()
    setActivePinia(createPinia())
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it.each([
    ['GeneralSettings', GeneralSettings, 'settings', 'system_name'],
    ['BackendSettings', BackendSettings, 'settings', 'log_level'],
    ['MonitoringSettings', MonitoringSettings, 'settings', 'retention_days'],
    ['NotificationsSettings', NotificationsSettings, 'notifications', 'email_address'],
  ] as const)('%s', async (_name, view, form, field) => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      const path = String(url).split('?')[0]
      if (path.endsWith('/settings')) return json([...INHERITED, field].map((key) => row(key, 'stored')))
      if (path.endsWith('/settings/time/config')) return json({ timezone: 'UTC', ntp_servers: [] })
      return json({ detail: 'not found' }, 404)
    }))

    const wrapper = mount(view, { global: { plugins: [i18n] } })
    await flushPromises()
    const filled = (wrapper.vm as unknown as Record<string, Record<string, unknown>>)[form]

    expect(filled[field]).toBe('stored') // the list was read
    for (const key of INHERITED) expect(Object.keys(filled)).not.toContain(key)
    expect(filled.constructor).toBe(Object)
  })
})
