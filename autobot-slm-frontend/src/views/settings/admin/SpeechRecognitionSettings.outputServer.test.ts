// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #23066 - how the speech page reads the saved speaking server: when it may, and again after a save. */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import SpeechRecognitionSettings from './SpeechRecognitionSettings.vue'
import en from '@/locales/en.json'

const getSetup = vi.fn()
const getServer = vi.fn()
const getOutputServer = vi.fn()
const saveOutputServer = vi.fn()
const listModels = vi.fn()

vi.mock('@/composables/useSpeechSetupApi', () => ({
  useSpeechSetupApi: () => ({ getSetup, getServer, getOutputServer, saveOutputServer, listModels }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const words = en.settings.admin.speechRecognitionSettings
const SPEAKS = { id: 'openai_compatible', external: true, languages: ['lv'], installed: true, configured: true }
const SETUP = { choice: null, providers: [], output_choice: null, output_providers: [SPEAKS] }
const SAVED = { base_url: 'http://speech.example:8000', model_id: 'm', voices: ['ada'], default_voice: 'ada', languages: ['lv'] }
const OUTPUT_FORM = '[data-test="output-server-address"]'

async function mountView() {
  const wrapper = mount(SpeechRecognitionSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('SpeechRecognitionSettings, the speaking server', () => {
  beforeEach(() => {
    getSetup.mockReset().mockResolvedValue(SETUP)
    getServer.mockReset().mockResolvedValue({ base_url: '', model_id: '' })
    getOutputServer.mockReset().mockResolvedValue(SAVED)
    saveOutputServer.mockReset().mockResolvedValue(SETUP)
    listModels.mockReset().mockResolvedValue({ supported: false, cache_writable: false, free_bytes: 0, models: [] })
  })

  it('shows no form, address or error to an account that may not read it', async () => {
    getOutputServer.mockRejectedValue(new HttpError(403, 'forbidden'))
    const wrapper = await mountView()

    expect(wrapper.find(OUTPUT_FORM).exists()).toBe(false)
    expect(wrapper.text()).not.toContain('speech.example')
    expect(wrapper.text()).not.toContain(words.failedToLoad)
    expect(wrapper.text()).not.toContain('forbidden')
  })

  it('does not ask a backend that does not offer the speech server for speaking', async () => {
    getSetup.mockResolvedValue({ ...SETUP, output_providers: [{ ...SPEAKS, id: 'local', external: false }] })
    const wrapper = await mountView()

    expect(getOutputServer).not.toHaveBeenCalled()
    expect(wrapper.find(OUTPUT_FORM).exists()).toBe(false)
  })

  it('reads the server again after a save and names the new address', async () => {
    const wrapper = await mountView()
    getOutputServer.mockResolvedValue({ ...SAVED, base_url: 'http://other.example:8000' })

    await wrapper.find(OUTPUT_FORM).element.closest('form')?.dispatchEvent(new Event('submit'))
    await flushPromises()

    expect(getOutputServer).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('sent to the speech server at http://other.example:8000.')
  })
})
