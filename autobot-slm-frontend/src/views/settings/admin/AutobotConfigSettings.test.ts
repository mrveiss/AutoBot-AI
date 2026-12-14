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
import {
  READ_ONLY_FIELDS,
  changedEditableFields,
  changedFields,
  fieldKind,
  parseNumber,
  readOnlyFor,
  sectionNames,
} from './autobotConfigSettings'
import en from '@/locales/en.json'

const api = vi.hoisted(() => ({ getSettings: vi.fn(), updateSettings: vi.fn() }))

vi.mock('@/composables/useAutobotApi', () => ({ useAutobotApi: () => api }))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

const CONFIG = {
  security: { enable_encryption: false, session_timeout_minutes: 30, api_key: '**********' },
  ui: { theme: 'dark', font_size: 'medium', animations: true },
  backend: { cors_origins: ['http://a.example'], llm: { unified: { provider: 'x' } }, server_host: 'host.example' },
  logging: { level: 'INFO', log_levels: { root: 'INFO' } },
  voice_interface: { enabled: true, voice: 'default', speech_rate: 1 },
  integrations: { providers: { token: '**********', retries: 3 }, note: null },
  version: '1.0',
}

async function mountView() {
  const wrapper = mount(AutobotConfigSettings, {
    global: { plugins: [i18n], stubs: { RouterLink: { props: ['to'], template: '<a class="rl"><slot /></a>' } } },
  })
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

  it('saves only the edited field of the edited section, never the masked placeholder', async () => {
    const wrapper = await mountView()
    await wrapper.find('[data-test="input-enable_encryption"]').trigger('click')
    await wrapper.find('[data-test="save-security"]').trigger('click')
    await flushPromises()
    expect(api.updateSettings).toHaveBeenCalledTimes(1)
    expect(api.updateSettings).toHaveBeenCalledWith({ security: { enable_encryption: true } })
  })

  it('shows every field of every section, including theme, llm and the voice settings', async () => {
    const wrapper = await mountView()
    for (const name of ['theme', 'llm', 'voice', 'speech_rate', 'server_host', 'log_levels']) {
      expect(wrapper.find(`[data-test="field-${name}"]`).exists()).toBe(true)
    }
    expect(wrapper.find('[data-test^="elsewhere-"]').exists()).toBe(false)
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

  it('sends nothing for an untouched section, including null and masked nested values', async () => {
    const wrapper = await mountView()
    for (const name of ['ui', 'integrations']) await wrapper.find(`[data-test="save-${name}"]`).trigger('click')
    await flushPromises()
    expect(api.updateSettings).not.toHaveBeenCalled()
  })

  it('sends only newer edits on a second save, treating the first save as the baseline', async () => {
    const wrapper = await mountView()
    await wrapper.find('[data-test="input-animations"]').trigger('click')
    await wrapper.find('[data-test="save-ui"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-test="save-ui"]').trigger('click')
    await flushPromises()
    expect(api.updateSettings).toHaveBeenCalledTimes(1)
    await wrapper.find('[data-test="field-theme"] input').setValue('light')
    await wrapper.find('[data-test="save-ui"]').trigger('click')
    await flushPromises()
    expect(api.updateSettings).toHaveBeenLastCalledWith({ ui: { theme: 'light' } })
  })

  it('does not show a section as saved when it was edited while the save was in flight', async () => {
    let resolve: (v: unknown) => void = () => {}
    api.updateSettings.mockReturnValueOnce(new Promise((r) => (resolve = r)))
    const wrapper = await mountView()
    await wrapper.find('[data-test="input-animations"]').trigger('click')
    await wrapper.find('[data-test="save-ui"]').trigger('click')
    await wrapper.find('[data-test="field-theme"] input').setValue('light')
    resolve({ status: 'success' })
    await flushPromises()
    expect(wrapper.text()).not.toContain(en.autobotConfigSettings.saved)
    await wrapper.find('[data-test="save-ui"]').trigger('click')
    await flushPromises()
    expect(api.updateSettings).toHaveBeenLastCalledWith({ ui: { theme: 'light' } })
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
    expect(api.updateSettings).toHaveBeenCalledWith({ backend: { cors_origins: ['http://b.example'] } })
  })

  it('renders the llm projection, server_host and log_levels read-only, with a note and an LLM link', async () => {
    const wrapper = await mountView()
    for (const name of ['llm', 'server_host', 'log_levels']) {
      expect(wrapper.find(`[data-test="readonly-${name}"]`).exists()).toBe(true)
      expect(wrapper.find(`[data-test="input-${name}"]`).exists()).toBe(false)
    }
    expect(wrapper.find('[data-test="field-llm"] textarea').exists()).toBe(false)
    expect(wrapper.text()).toContain(en.autobotConfigSettings.readOnly.serverHost)
    expect(wrapper.find('[data-test="readonly-link-llm"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="readonly-link-server_host"]').exists()).toBe(false)
  })

  it('never sends a read-only field, even when the draft of one was changed', async () => {
    const wrapper = await mountView()
    // The read-only editors do not exist in the DOM, so change the drafts the way a stale editor would.
    const vm = wrapper.vm as unknown as { drafts: Record<string, Record<string, unknown>> }
    vm.drafts.backend.llm = { unified: { provider: 'changed' } }
    vm.drafts.backend.server_host = 'changed.example'
    vm.drafts.logging.log_levels = { root: 'DEBUG' }
    await wrapper.find('[data-test="section-backend"] textarea').setValue('["http://b.example"]')
    await wrapper.find('[data-test="save-backend"]').trigger('click')
    await wrapper.find('[data-test="save-logging"]').trigger('click')
    await flushPromises()
    expect(api.updateSettings).toHaveBeenCalledTimes(1)
    expect(api.updateSettings).toHaveBeenCalledWith({ backend: { cors_origins: ['http://b.example'] } })
  })

  it('keeps a section save disabled until its own request settles, and sends no duplicate', async () => {
    const resolvers: Array<(v: unknown) => void> = []
    api.updateSettings.mockImplementation(() => new Promise((r) => resolvers.push(r)))
    const wrapper = await mountView()
    await wrapper.find('[data-test="field-theme"] input').setValue('light')
    await wrapper.find('[data-test="save-ui"]').trigger('click')
    await wrapper.find('[data-test="field-theme"] input').setValue('blue')
    expect(wrapper.find('[data-test="save-ui"]').attributes('disabled')).toBeDefined()
    await wrapper.find('[data-test="save-ui"]').trigger('click')
    expect(api.updateSettings).toHaveBeenCalledTimes(1)
    // another section is not blocked by the pending ui save
    await wrapper.find('[data-test="input-enable_encryption"]').trigger('click')
    await wrapper.find('[data-test="save-security"]').trigger('click')
    expect(api.updateSettings).toHaveBeenCalledTimes(2)
    resolvers[0]({ status: 'success' })
    await flushPromises()
    expect(wrapper.find('[data-test="save-ui"]').attributes('disabled')).toBeUndefined()
    await wrapper.find('[data-test="save-ui"]').trigger('click')
    expect(api.updateSettings).toHaveBeenLastCalledWith({ ui: { theme: 'blue' } })
    resolvers[2]({ status: 'success' })
    resolvers[1]({ status: 'success' })
    await flushPromises()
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
    await wrapper.find('[data-test="input-animations"]').trigger('click')
    await wrapper.find('[data-test="save-ui"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="config-error"]').text()).toContain('conflict')
    expect(wrapper.find('[data-test="section-ui"]').exists()).toBe(true)
  })
})

describe('autobotConfigSettings helpers', () => {
  it('changedEditableFields leaves out every read-only path, each with a stated reason', () => {
    // Each section gets only its own fields, so every assertion pins exactly that section's read-only paths.
    const backendBase = { llm: { unified: 1 }, server_host: 'a', x: 1 }
    const backendDraft = { llm: { unified: 2 }, server_host: 'b', x: 2 }
    expect(changedEditableFields('backend', backendBase, backendDraft)).toEqual({ x: 2 })
    const loggingBase = { log_levels: { root: 'INFO' }, level: 'INFO' }
    const loggingDraft = { log_levels: { root: 'DEBUG' }, level: 'DEBUG' }
    expect(changedEditableFields('logging', loggingBase, loggingDraft)).toEqual({ level: 'DEBUG' })
    // A path is read-only only in its own section: the same names elsewhere are ordinary fields.
    expect(changedEditableFields('ui', backendBase, backendDraft)).toEqual({ llm: { unified: 2 }, server_host: 'b', x: 2 })
    expect(readOnlyFor('backend', 'x')).toBeUndefined()
    for (const entry of Object.values(READ_ONLY_FIELDS)) expect(entry.reason.length).toBeGreaterThan(10)
  })

  it('types fields from their loaded value', () => {
    expect(fieldKind(true)).toBe('boolean')
    expect(fieldKind(3)).toBe('number')
    expect(fieldKind('a')).toBe('string')
    expect(fieldKind([])).toBe('json')
    expect(fieldKind(null)).toBe('json')
  })

  it('lists the sections', () => {
    expect(sectionNames(CONFIG)).toEqual(['security', 'ui', 'backend', 'logging', 'voice_interface', 'integrations'])
  })

  it('lists only changed leaves, keeping object nesting and comparing lists whole', () => {
    const base = { a: 1, b: { c: 'x', d: [1] }, e: null }
    expect(changedFields(base, structuredClone(base))).toEqual({})
    expect(changedFields(base, { a: 1, b: { c: 'y', d: [1, 2] }, e: null, f: 0 })).toEqual({
      b: { c: 'y', d: [1, 2] },
      f: 0,
    })
  })

  it('reads a number only when it is finite', () => {
    expect(parseNumber('4.5')).toBe(4.5)
    expect(parseNumber('')).toBeNull()
    expect(parseNumber('abc')).toBeNull()
  })
})
