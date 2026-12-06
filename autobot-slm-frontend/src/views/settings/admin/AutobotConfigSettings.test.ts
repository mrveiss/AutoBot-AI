// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #19802 - the AutoBot config view: loads the whole blob, one section per top-level key, saves only the
 * edited section, shows every field, and surfaces load and save errors.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import AutobotConfigSettings from './AutobotConfigSettings.vue'
import { fieldKind, parseNumber, sectionNames } from './autobotConfigSettings'
import en from '@/locales/en.json'

const api = vi.hoisted(() => ({ getSettings: vi.fn(), updateSettings: vi.fn() }))

vi.mock('@/composables/useAutobotApi', () => ({ useAutobotApi: () => api }))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

const CONFIG = {
  security: { enable_encryption: false, session_timeout_minutes: 30, api_key: '**********' },
  ui: { theme: 'dark', font_size: 'medium', animations: true },
  backend: { cors_origins: ['http://a.example'], llm: { provider: 'x' } },
  voice_interface: { enabled: true, voice: 'default', speech_rate: 1 },
  integrations: { providers: { token: '**********', retries: 3 }, note: null },
  version: '1.0',
}

async function mountView() {
  const wrapper = mount(AutobotConfigSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('AutobotConfigSettings', () => {
  beforeEach(() => {
    api.getSettings.mockReset().mockResolvedValue(structuredClone(CONFIG))
    api.updateSettings.mockReset().mockResolvedValue({ status: 'success' })
  })

  it('renders one section per object key and skips scalar top-level values', async () => {
    const wrapper = await mountView()
    for (const name of ['security', 'ui', 'backend', 'voice_interface', 'integrations']) {
      expect(wrapper.find(`[data-test="section-${name}"]`).exists()).toBe(true)
    }
    expect(wrapper.find('[data-test="section-version"]').exists()).toBe(false)
  })

  it('saves only the edited section, keeping masked placeholders as loaded', async () => {
    const wrapper = await mountView()
    await wrapper.find('[data-test="input-enable_encryption"]').trigger('click')
    await wrapper.find('[data-test="save-security"]').trigger('click')
    await flushPromises()
    expect(api.updateSettings).toHaveBeenCalledTimes(1)
    expect(api.updateSettings).toHaveBeenCalledWith({
      security: { enable_encryption: true, session_timeout_minutes: 30, api_key: '**********' },
    })
  })

  it('shows every field of every section, including theme, llm and the voice settings', async () => {
    const wrapper = await mountView()
    for (const name of ['theme', 'llm', 'voice', 'speech_rate']) {
      expect(wrapper.find(`[data-test="field-${name}"]`).exists()).toBe(true)
    }
    expect(wrapper.find('[data-test^="elsewhere-"]').exists()).toBe(false)
    await wrapper.find('[data-test="save-ui"]').trigger('click')
    await flushPromises()
    expect(api.updateSettings).toHaveBeenCalledWith({ ui: CONFIG.ui })
  })

  it('disables save while a number field holds no valid number', async () => {
    const wrapper = await mountView()
    const input = wrapper.find('[data-test="section-security"] input[type="number"]')
    await input.setValue('')
    expect(wrapper.find('[data-test="save-security"]').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain(en.autobotConfigSettings.invalidNumber)
    await input.setValue('45')
    expect(wrapper.find('[data-test="save-security"]').attributes('disabled')).toBeUndefined()
  })

  it('renders a non-object value inside a section as JSON and sends it back unchanged', async () => {
    const wrapper = await mountView()
    const area = wrapper.find('[data-test="field-note"] textarea')
    expect((area.element as HTMLTextAreaElement).value).toBe('null')
    await wrapper.find('[data-test="save-integrations"]').trigger('click')
    await flushPromises()
    expect(api.updateSettings.mock.calls[0][0].integrations.note).toBeNull()
  })

  it('sends a masked placeholder inside a nested JSON field back unchanged when it is not edited', async () => {
    const wrapper = await mountView()
    await wrapper.find('[data-test="save-integrations"]').trigger('click')
    await flushPromises()
    expect(api.updateSettings).toHaveBeenCalledWith({ integrations: CONFIG.integrations })
  })

  it('blocks a save while a JSON field is invalid and sends the parsed list once fixed', async () => {
    const wrapper = await mountView()
    const area = wrapper.find('[data-test="section-backend"] textarea')
    await area.setValue('[')
    expect(wrapper.find('[data-test="save-backend"]').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('Not valid JSON')
    await area.setValue('["http://b.example"]')
    await wrapper.find('[data-test="save-backend"]').trigger('click')
    await flushPromises()
    expect(api.updateSettings).toHaveBeenCalledWith({
      backend: { cors_origins: ['http://b.example'], llm: CONFIG.backend.llm },
    })
  })

  it('shows the load error and a reload button when the config cannot be read', async () => {
    api.getSettings.mockRejectedValueOnce(new Error('boom'))
    const wrapper = await mountView()
    expect(wrapper.find('[data-test="config-error"]').text()).toContain('boom')
    api.getSettings.mockResolvedValueOnce(structuredClone(CONFIG))
    await wrapper.find('[data-test="reload"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="section-ui"]').exists()).toBe(true)
  })

  it('shows the save error and keeps the draft', async () => {
    api.updateSettings.mockRejectedValueOnce(new Error('conflict'))
    const wrapper = await mountView()
    await wrapper.find('[data-test="save-ui"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="config-error"]').text()).toContain('conflict')
    expect(wrapper.find('[data-test="section-ui"]').exists()).toBe(true)
  })
})

describe('autobotConfigSettings helpers', () => {
  it('types fields from their loaded value', () => {
    expect(fieldKind(true)).toBe('boolean')
    expect(fieldKind(3)).toBe('number')
    expect(fieldKind('a')).toBe('string')
    expect(fieldKind([])).toBe('json')
    expect(fieldKind(null)).toBe('json')
  })

  it('lists the sections', () => {
    expect(sectionNames(CONFIG)).toEqual(['security', 'ui', 'backend', 'voice_interface', 'integrations'])
  })

  it('reads a number only when it is finite', () => {
    expect(parseNumber('4.5')).toBe(4.5)
    expect(parseNumber('')).toBeNull()
    expect(parseNumber('abc')).toBeNull()
  })
})
