// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #17813: the desktop connection settings in the SLM, against the main backend's /vnc/connection routes.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseSwitch, HttpError } from '@autobot/ui'
import en from '@/locales/en.json'
import { backendClient } from '@/testing/mockAutobotBackendClient'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

import DesktopConnectionSettings from './DesktopConnectionSettings.vue'

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const stored = () => ({
  auto_reconnect: true, reconnect_delay_ms: 2000, max_reconnect_attempts: 5,
  quality: { compression_level: 3, quality: 7, encoding: 'tight' },
})
const answers = (settings: () => Promise<unknown>) =>
  backendClient.get.mockImplementation(async (path: string) =>
    path === '/vnc/connection/settings' ? await settings() : { vnc_running: true, latency_ms: 12 })
let wrapper: VueWrapper

async function open() {
  wrapper = mount(DesktopConnectionSettings, { global: { plugins: [i18n] } })
  await flushPromises()
}
const at = (id: string) => wrapper.find(`[data-testid="${id}"]`)

describe('DesktopConnectionSettings (#17813)', () => {
  beforeEach(() => {
    backendClient.get.mockReset()
    backendClient.post.mockReset().mockResolvedValue({ status: 'success' })
    answers(async () => stored())
  })
  afterEach(() => wrapper.unmount())

  it('marks the stored preset and stores another one', async () => {
    await open()
    expect(at('preset-high').attributes('aria-pressed')).toBe('true')
    expect(at('connection-metrics').text()).toContain(en.settings.desktopConnection.running)
    await at('preset-low').trigger('click')
    await flushPromises()
    expect(backendClient.post).toHaveBeenCalledWith('/vnc/connection/settings', {
      ...stored(), quality: { compression_level: 9, quality: 2, encoding: 'tight' },
    })
    expect(at('preset-low').attributes('aria-pressed')).toBe('true')
  })

  it('stores the reconnect switch', async () => {
    await open()
    await wrapper.findComponent(BaseSwitch).trigger('click')
    await flushPromises()
    expect(backendClient.post).toHaveBeenCalledWith('/vnc/connection/settings', { ...stored(), auto_reconnect: false })
  })

  it('shows a failed change and what the server still holds', async () => {
    backendClient.post.mockRejectedValue(HttpError.withDetail(503, 'Error', 'could not store'))
    await open()
    await at('preset-low').trigger('click')
    await flushPromises()
    expect(at('connection-save-failed').text()).toContain('could not store')
    expect(at('preset-high').attributes('aria-pressed')).toBe('true')
  })

  it('settings that cannot be read are an error with a retry', async () => {
    answers(async () => {
      throw HttpError.withDetail(403, 'Forbidden', 'administrators only')
    })
    await open()
    expect(at('connection-load-failed').text()).toContain('administrators only')
    answers(async () => stored())
    await at('connection-retry').trigger('click')
    await flushPromises()
    expect(at('connection-load-failed').exists()).toBe(false)
    expect(at('preset-high').exists()).toBe(true)
  })

  it('a connection status that cannot be read stays an error until a read succeeds', async () => {
    let reply: () => Promise<unknown> = async () => {
      throw HttpError.withDetail(503, 'Error', 'no status')
    }
    backendClient.get.mockImplementation((path: string) =>
      path === '/vnc/connection/settings' ? Promise.resolve(stored()) : reply())
    await open()
    expect(at('metrics-failed').text()).toContain('no status')
    expect(at('connection-metrics').exists()).toBe(false)
    let answer: (value: unknown) => void = () => undefined
    reply = () => new Promise((resolve) => (answer = resolve))
    await at('metrics-retry').trigger('click')
    await flushPromises()
    expect(at('metrics-failed').exists()).toBe(true)
    answer({ vnc_running: true, latency_ms: 12 })
    await flushPromises()
    expect(at('metrics-failed').exists()).toBe(false)
    expect(at('connection-metrics').exists()).toBe(true)
  })
})
