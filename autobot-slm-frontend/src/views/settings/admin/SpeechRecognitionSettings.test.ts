// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #24187 - the speech recognition page: an unconfigured install is shown as such with no engine
 * preselected, every option says whether audio leaves AutoBot, and only Save stores a choice.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import SpeechRecognitionSettings from './SpeechRecognitionSettings.vue'
import en from '@/locales/en.json'

const getSetup = vi.fn()
const saveChoice = vi.fn()

vi.mock('@/composables/useSpeechSetupApi', () => ({
  useSpeechSetupApi: () => ({ getSetup, saveChoice }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const PROVIDERS = [{ id: 'acme', name: 'Acme Speech', configured: false, languages: ['en'] }]

async function mountView() {
  const wrapper = mount(SpeechRecognitionSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

const checked = (wrapper: Awaited<ReturnType<typeof mountView>>) =>
  wrapper.findAll('input[type="radio"]').filter((r) => (r.element as HTMLInputElement).checked)

describe('SpeechRecognitionSettings', () => {
  beforeEach(() => {
    getSetup.mockReset().mockResolvedValue({ choice: null, providers: PROVIDERS })
    saveChoice.mockReset().mockResolvedValue({ choice: 'local', providers: PROVIDERS })
  })

  it('shows an unconfigured install as not configured, saves nothing', async () => {
    const wrapper = await mountView()

    expect(checked(wrapper).map((r) => r.attributes('data-test'))).toEqual(['choice-none'])
    expect(wrapper.find('[data-test="save"]').attributes('disabled')).toBeDefined()
    expect(saveChoice).not.toHaveBeenCalled()
  })

  it('says for each option whether audio leaves AutoBot', async () => {
    const text = (await mountView()).text()

    expect(text).toContain('audio stays on AutoBot')
    expect(text).toContain('Audio is sent to Acme Speech')
    expect(text).toContain('No key is stored')
  })

  it('stores the picked choice only on Save, and not configured as null', async () => {
    getSetup.mockResolvedValue({ choice: 'local', providers: PROVIDERS })
    const wrapper = await mountView()

    await wrapper.find('[data-test="choice-none"]').setValue(true)
    expect(saveChoice).not.toHaveBeenCalled()
    await wrapper.find('[data-test="save"]').trigger('click')

    expect(saveChoice).toHaveBeenCalledWith(null, false)
  })
})
