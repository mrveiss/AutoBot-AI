// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #19217 — the SLM web research editor: loads every setting, saves only what changed,
 * switches through enable/disable, says "saved, takes effect after a restart" for a
 * saved_not_applied answer, treats a 503 status as an unavailable researcher (not a
 * broken page), and marks exactly the settings the backend does not enforce yet.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { HttpError } from '@autobot/ui'
import { createI18n } from 'vue-i18n'
import WebResearchSettings from './WebResearchSettings.vue'
import en from '@/locales/en.json'

const api = vi.hoisted(() => ({
  getSettings: vi.fn(),
  updateSettings: vi.fn(),
  enable: vi.fn(),
  disable: vi.fn(),
  getStatus: vi.fn(),
  clearCache: vi.fn(),
  resetCircuitBreakers: vi.fn(),
}))

vi.mock('@/composables/useWebResearchAdminApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/composables/useWebResearchAdminApi')>()),
  useWebResearchAdminApi: () => api,
}))
vi.mock('@/composables/useAutobotApi', () => ({
  autobotApiErrorMessage: (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback),
}))

const copy = en.settings.admin.webResearchSettings
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

const SETTINGS = {
  enabled: false,
  require_user_confirmation: true,
  preferred_method: 'basic',
  max_results: 5,
  timeout_seconds: 30,
  auto_research_threshold: 0.3,
  rate_limit_requests: 5,
  rate_limit_window: 60,
  daily_limit: 100,
  quality_threshold: 0.5,
  store_results_in_kb: true,
  filter_adult_content: true,
  anonymize_requests: true,
  third_party_fast_paths_enabled: false,
}
const STATUS = {
  status: 'success',
  enabled: false,
  preferred_method: 'basic',
  cache_stats: { cache_size: 7, rate_limiter: { current_requests: 1, max_requests: 5 } },
  circuit_breakers: {},
  timestamp: 't',
}

async function mountView() {
  const wrapper = mount(WebResearchSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('WebResearchSettings (SLM, #19217)', () => {
  beforeEach(() => {
    Object.values(api).forEach((fn) => fn.mockReset())
    api.getSettings.mockResolvedValue({ ...SETTINGS })
    api.getStatus.mockResolvedValue({ ...STATUS })
    api.updateSettings.mockResolvedValue({ status: 'success', message: 'ok', settings: { ...SETTINGS, max_results: 9 }, timestamp: 't' })
    api.enable.mockResolvedValue({ status: 'success', message: 'ok', enabled: true, timestamp: 't' })
    api.disable.mockResolvedValue({ status: 'success', message: 'ok', enabled: false, timestamp: 't' })
    api.clearCache.mockResolvedValue({ status: 'success', message: 'ok', timestamp: 't' })
    api.resetCircuitBreakers.mockResolvedValue({ status: 'success', message: 'ok', timestamp: 't' })
  })

  it('loads the settings into the form and the status into the cards', async () => {
    const wrapper = await mountView()
    expect((wrapper.find('#wr-max_results').element as HTMLInputElement).value).toBe('5')
    expect((wrapper.find('#wr-daily_limit').element as HTMLInputElement).value).toBe('100')
    expect((wrapper.find('#wr-preferred_method').element as HTMLSelectElement).value).toBe('basic')
    expect(wrapper.find('[data-test="card-cache"]').text()).toBe('7')
    expect(wrapper.find('[data-test="card-rate"]').text()).toBe('1 / 5')
    expect(wrapper.find('[data-test="card-researcher"]').text()).toBe(copy.researcher_ok)
  })

  it('ties every numeric input to a label and states its range', async () => {
    const wrapper = await mountView()
    const label = wrapper.find('label[for="wr-max_results"]')
    expect(label.text()).toBe(copy.field_max_results)
    expect(wrapper.find('#wr-max_results').attributes('max')).toBe('50')
    expect(wrapper.find('#wr-daily_limit').attributes('max')).toBeUndefined()
  })

  it('saves only the changed fields', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('[data-test="save"]').attributes('disabled')).toBeDefined()
    await wrapper.find('#wr-max_results').setValue('9')
    await wrapper.find('[data-test="settings-form"]').trigger('submit')
    await flushPromises()
    expect(api.updateSettings).toHaveBeenCalledTimes(1)
    expect(api.updateSettings).toHaveBeenCalledWith({ max_results: 9 })
    expect(wrapper.text()).toContain(copy.saved)
  })

  it('blocks a save while a value is out of range', async () => {
    const wrapper = await mountView()
    await wrapper.find('#wr-max_results').setValue('99')
    expect(wrapper.find('[data-test="save"]').attributes('disabled')).toBeDefined()
    await wrapper.find('[data-test="settings-form"]').trigger('submit')
    expect(api.updateSettings).not.toHaveBeenCalled()
  })

  it('the enable switch calls enable, then disable', async () => {
    const wrapper = await mountView()
    await wrapper.find('[data-test="enable-switch"]').trigger('click')
    await flushPromises()
    expect(api.enable).toHaveBeenCalledTimes(1)
    expect(api.disable).not.toHaveBeenCalled()
    await wrapper.find('[data-test="enable-switch"]').trigger('click')
    await flushPromises()
    expect(api.disable).toHaveBeenCalledTimes(1)
  })

  it('shows a warning, not plain success, for saved_not_applied', async () => {
    api.updateSettings.mockResolvedValue({ status: 'saved_not_applied', message: 'x', settings: { ...SETTINGS, max_results: 9 }, timestamp: 't' })
    const wrapper = await mountView()
    await wrapper.find('#wr-max_results').setValue('9')
    await wrapper.find('[data-test="settings-form"]').trigger('submit')
    await flushPromises()
    const warning = wrapper.find('[data-test="saved-not-applied"]')
    expect(warning.exists()).toBe(true)
    expect(warning.text()).toContain(copy.savedNotApplied)
    expect(wrapper.text()).not.toContain(copy.saved + '\n')
  })

  it('shows the same warning when enable answers saved_not_applied', async () => {
    api.enable.mockResolvedValue({ status: 'saved_not_applied', message: 'x', enabled: true, timestamp: 't' })
    const wrapper = await mountView()
    await wrapper.find('[data-test="enable-switch"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="saved-not-applied"]').exists()).toBe(true)
  })

  it('a 503 status is an unavailable researcher, and the page still renders', async () => {
    api.getStatus.mockRejectedValue(new HttpError(503, 'Service Unavailable'))
    const wrapper = await mountView()
    expect(wrapper.find('[data-test="researcher-unavailable"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="card-researcher"]').text()).toBe(copy.researcher_unavailable)
    expect(wrapper.find('[data-test="settings-form"]').exists()).toBe(true)
    expect(wrapper.text()).not.toContain(copy.statusFailed)
  })

  it('marks the settings without effect, and says which settings cover a chat search', async () => {
    const wrapper = await mountView()
    const notes = wrapper.findAll('[data-test="not-enforced"]')
    // The threshold, the confirmation and the knowledge base switch, in the order of the form
    expect(notes.map((n) => n.text())).toEqual([copy.notEnforced, copy.notEnforced, copy.notEnforced])
    expect(notes[0].element.parentElement!.querySelector('#wr-auto_research_threshold')).not.toBeNull()
    for (const [note, key] of [[notes[1], 'require_user_confirmation'], [notes[2], 'store_results_in_kb']] as const) {
      expect(note.element.parentElement!.textContent).toContain(copy[`field_${key}`])
    }
    const scope = wrapper.find('[data-test="settings-scope"]').text()
    expect(scope).toBe(copy.scope)
    expect(scope).toContain(copy.field_anonymize_requests)
    expect(scope).toContain(copy.field_filter_adult_content)
  })

  it('clears the cache, and shows reset only when there are breakers', async () => {
    let wrapper = await mountView()
    expect(wrapper.find('[data-test="reset-breakers"]').exists()).toBe(false)
    await wrapper.find('[data-test="clear-cache"]').trigger('click')
    await flushPromises()
    expect(api.clearCache).toHaveBeenCalledTimes(1)

    api.getStatus.mockResolvedValue({ ...STATUS, circuit_breakers: { duckduckgo: { state: 'open' } } })
    wrapper = await mountView()
    await wrapper.find('[data-test="reset-breakers"]').trigger('click')
    await flushPromises()
    expect(api.resetCircuitBreakers).toHaveBeenCalledTimes(1)
  })

  describe('third-party fast paths toggle', () => {
    const body = (sel: string) => document.body.querySelector(sel) as HTMLElement | null
    const putResult = (on: boolean) => ({
  status: 'success',
  message: 'ok',
  settings: { ...SETTINGS, third_party_fast_paths_enabled: on },
  timestamp: 't',
})

    it('renders off by default from the GET, with help text that names the egress', async () => {
      const wrapper = await mountView()
      const sw = wrapper.find('[data-test="third-party-switch"]')
      expect(sw.exists()).toBe(true)
      expect(sw.attributes('aria-checked')).toBe('false')
      expect(wrapper.find('[data-test="third-party-help"]').text()).toBe(copy.thirdPartyHelp)
      expect(copy.thirdPartyHelp).toMatch(/URLs and search queries are sent to a third-party/)
      expect(copy.thirdPartyHelp).toMatch(/default is off/)
      wrapper.unmount()
    })

    it('turning it on asks first, then PUTs true', async () => {
      api.updateSettings.mockResolvedValue(putResult(true))
      const wrapper = await mountView()
      await wrapper.find('[data-test="third-party-switch"]').trigger('click')
      await flushPromises()
      expect(api.updateSettings).not.toHaveBeenCalled()
      expect(body('[data-test="third-party-confirm"]')).not.toBeNull()
      body('[data-test="third-party-confirm"]')!.click()
      await flushPromises()
      expect(api.updateSettings).toHaveBeenCalledTimes(1)
      expect(api.updateSettings).toHaveBeenCalledWith({ third_party_fast_paths_enabled: true })
      expect(wrapper.find('[data-test="third-party-switch"]').attributes('aria-checked')).toBe('true')
      wrapper.unmount()
    })

    it('declining sends nothing', async () => {
      const wrapper = await mountView()
      await wrapper.find('[data-test="third-party-switch"]').trigger('click')
      await flushPromises()
      body('[data-test="third-party-cancel"]')!.click()
      await flushPromises()
      expect(api.updateSettings).not.toHaveBeenCalled()
      expect(wrapper.find('[data-test="third-party-switch"]').attributes('aria-checked')).toBe('false')
      wrapper.unmount()
    })

    it('turning it off PUTs false without a confirmation', async () => {
      api.getSettings.mockResolvedValue({ ...SETTINGS, third_party_fast_paths_enabled: true })
      api.updateSettings.mockResolvedValue(putResult(false))
      const wrapper = await mountView()
      await wrapper.find('[data-test="third-party-switch"]').trigger('click')
      await flushPromises()
      expect(body('[data-test="third-party-confirm"]')).toBeNull()
      expect(api.updateSettings).toHaveBeenCalledTimes(1)
      expect(api.updateSettings).toHaveBeenCalledWith({ third_party_fast_paths_enabled: false })
      wrapper.unmount()
    })

    it('keeps unsaved edits and PUTs only the toggle', async () => {
      api.updateSettings.mockResolvedValue(putResult(true))
      const wrapper = await mountView()
      await wrapper.find('#wr-max_results').setValue('9')
      await wrapper.find('[data-test="third-party-switch"]').trigger('click')
      await flushPromises()
      body('[data-test="third-party-confirm"]')!.click()
      await flushPromises()
      expect(api.updateSettings).toHaveBeenCalledTimes(1)
      expect(api.updateSettings).toHaveBeenCalledWith({ third_party_fast_paths_enabled: true })
      expect((wrapper.find('#wr-max_results').element as HTMLInputElement).value).toBe('9')
      expect(wrapper.find('[data-test="third-party-switch"]').attributes('aria-checked')).toBe('true')
      wrapper.unmount()
    })

    it('a save response that predates a toggle does not revert the gate', async () => {
      let resolveSave: (v: unknown) => void = () => {}
      api.updateSettings.mockImplementation((body: Record<string, unknown>) =>
        'third_party_fast_paths_enabled' in body
          ? Promise.resolve(putResult(true))
          : new Promise((resolve) => { resolveSave = resolve }),
      )
      const wrapper = await mountView()
      await wrapper.find('#wr-max_results').setValue('9')
      await wrapper.find('[data-test="save"]').trigger('submit')
      await wrapper.find('[data-test="third-party-switch"]').trigger('click')
      await flushPromises()
      body('[data-test="third-party-confirm"]')!.click()
      await flushPromises()
      expect(wrapper.find('[data-test="third-party-switch"]').attributes('aria-checked')).toBe('true')
      const stale = { ...SETTINGS, max_results: 9, third_party_fast_paths_enabled: false }
      resolveSave({ ...putResult(false), settings: stale })
      await flushPromises()
      expect(wrapper.find('[data-test="third-party-switch"]').attributes('aria-checked')).toBe('true')
      expect((wrapper.find('#wr-max_results').element as HTMLInputElement).value).toBe('9')
      wrapper.unmount()
    })

    it('a save with no concurrent toggle takes the gate the server echoes', async () => {
      const echoed = { ...SETTINGS, max_results: 9, third_party_fast_paths_enabled: true }
      api.updateSettings.mockResolvedValue({ ...putResult(true), settings: echoed })
      const wrapper = await mountView()
      await wrapper.find('#wr-max_results').setValue('9')
      await wrapper.find('[data-test="save"]').trigger('submit')
      await flushPromises()
      expect(wrapper.find('[data-test="third-party-switch"]').attributes('aria-checked')).toBe('true')
      wrapper.unmount()
    })

    it('a toggle echo carrying another admin\'s value updates untouched fields and keeps unsaved edits', async () => {
      const echoed = { ...SETTINGS, max_results: 9, timeout_seconds: 45, third_party_fast_paths_enabled: true }
      api.updateSettings.mockResolvedValue({ ...putResult(true), settings: echoed })
      const wrapper = await mountView()
      await wrapper.find('#wr-timeout_seconds').setValue('60')
      await wrapper.find('[data-test="third-party-switch"]').trigger('click')
      await flushPromises()
      body('[data-test="third-party-confirm"]')!.click()
      await flushPromises()
      expect((wrapper.find('#wr-max_results').element as HTMLInputElement).value).toBe('9')
      expect((wrapper.find('#wr-timeout_seconds').element as HTMLInputElement).value).toBe('60')
      await wrapper.find('[data-test="save"]').trigger('submit')
      await flushPromises()
      expect(api.updateSettings).toHaveBeenLastCalledWith({ timeout_seconds: 60 })
      wrapper.unmount()
    })
  })
})
