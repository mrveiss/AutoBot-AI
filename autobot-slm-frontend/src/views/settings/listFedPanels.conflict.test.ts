// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #22424: the panels fed by the settings list refuse to overwrite a value someone else changed since they
 * loaded, and offer to reload. A write against the current value goes through.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import type { Component } from 'vue'
import { BaseAlert } from '@autobot/ui'
import en from '@/locales/en.json'
import BackendSettings from './BackendSettings.vue'
import GeneralSettings from './GeneralSettings.vue'
import MonitoringSettings from './MonitoringSettings.vue'
import NotificationsSettings from './NotificationsSettings.vue'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/composables/useAutobotApi', () => ({
  useAutobotApi: () => ({ probeBackendHealth: async () => ({ ok: true, status: 200 }) }),
}))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const RELOAD = '[data-test="reload-policy"]'

type Vm = Record<string, (...args: string[]) => Promise<void>>

/** Panel, a setting it shows, and how it saves. */
const PANELS: [string, Component, string, (vm: Vm) => Promise<void>][] = [
  ['General', GeneralSettings, 'system_name', (vm) => vm.saveAllSettings()],
  ['Notifications', NotificationsSettings, 'node_health_alerts', (vm) => vm.saveSettings()],
  ['Monitoring', MonitoringSettings, 'grafana_url', (vm) => vm.saveSetting('grafana_url', 'https://g.example.test')],
  ['Backend', BackendSettings, 'log_level', (vm) => vm.saveSetting('log_level', 'DEBUG')],
]

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

describe.each(PANELS)('%s settings', (_name, panel, key, save) => {
  let stored: string
  /** Whether the list holds the setting; it is stored either way, as if created right after the list was read. */
  let listed: boolean
  let readable: boolean
  let writes: { url: string; method: string; ifMatch: string | undefined }[]

  beforeEach(() => {
    setActivePinia(createPinia())
    stored = 'v1'
    listed = true
    readable = true
    writes = []
    vi.stubGlobal('fetch', vi.fn(async (input: unknown, init: RequestInit = {}) => {
      const url = String(input)
      const method = init.method ?? 'GET'
      if (method === 'GET') {
        if (!readable) return json({ detail: 'refused' }, 403) // the client neither retries it nor ends the session
        if (url.endsWith('/api/settings')) return json(listed ? [{ key, value: 'x', version: stored }] : [])
        return json({ timezone: 'UTC', ntp_servers: [] })
      }
      const ifMatch = (init.headers as Record<string, string>)['If-Match']
      writes.push({ url, method, ifMatch })
      const stale = url.endsWith(`/${key}`) && ifMatch !== `"${stored}"`
      return stale ? json({ detail: { code: 'settings_version_conflict' } }, 409) : json({ key, value: 'x' })
    }))
  })

  afterEach(() => vi.unstubAllGlobals())

  async function loaded(): Promise<VueWrapper> {
    const wrapper = mount(panel, { global: { plugins: [i18n] } })
    await flushPromises()
    return wrapper
  }

  it('saves with the version it loaded', async () => {
    const wrapper = await loaded()
    await save(wrapper.vm as unknown as Vm)
    await flushPromises()
    expect(writes.find((w) => w.url.endsWith(`/${key}`))?.ifMatch).toBe('"v1"')
    expect(wrapper.find(RELOAD).exists()).toBe(false)
  })

  it('offers to reload when the setting changed meanwhile, and the next save goes through', async () => {
    const wrapper = await loaded()
    stored = 'v2'
    await save(wrapper.vm as unknown as Vm)
    await flushPromises()
    expect(wrapper.text()).toContain(en.settings.settingConflict.message)

    await wrapper.find(RELOAD).trigger('click')
    await flushPromises()
    expect(wrapper.find(RELOAD).exists()).toBe(false)

    await save(wrapper.vm as unknown as Vm)
    await flushPromises()
    expect(writes.some((w) => w.ifMatch === '"v2"')).toBe(true)
    expect(wrapper.find(RELOAD).exists()).toBe(false)
  })

  it('has nothing to save when the stored values could not be read', async () => {
    const disabled = (wrapper: VueWrapper) => wrapper.findAll('button:disabled, select:disabled').length
    const usual = disabled(await loaded())
    readable = false
    const wrapper = await loaded()
    const alerts = wrapper.findAllComponents(BaseAlert).map((alert) => alert.props('variant'))
    expect(alerts, 'loading is over and failed').toContain('error')
    expect((wrapper.vm as unknown as { loaded: boolean }).loaded).toBe(false)
    expect(disabled(wrapper)).toBeGreaterThan(usual)
  })

  it('offers to reload when someone else created the missing setting meanwhile', async () => {
    listed = false
    const wrapper = await loaded()
    await save(wrapper.vm as unknown as Vm)
    await flushPromises()
    expect(writes.find((w) => w.url.endsWith(`/${key}`))?.method).toBe('POST')
    expect(wrapper.find(RELOAD).exists()).toBe(true)
  })
})
