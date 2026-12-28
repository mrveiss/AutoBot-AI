// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** #24022, #24187: where a language is chosen, a missing speech model is said and the SLM page linked. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import SpeechModelHint from '@/components/speech/SpeechModelHint.vue'
import en from '@/i18n/locales/en.json'

const get = vi.fn()

vi.mock('@/utils/ApiClient', () => ({ default: { get: (path: string) => get(path) } }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ isAdmin: true }) }))
vi.mock('@/config/ssot-config', () => ({ getSLMAdminUrl: () => 'https://slm.example' }))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

async function mountHint(language: string) {
  const wrapper = mount(SpeechModelHint, { props: { language }, global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('SpeechModelHint', () => {
  beforeEach(() => {
    get.mockReset().mockResolvedValue({ supported: true, models: [{ language_codes: ['lv'], state: 'not_installed' }] })
  })

  it('says the model is missing and links to the SLM page', async () => {
    const wrapper = await mountHint('lv-LV')

    expect(wrapper.text()).toContain(en.speechRecognition.modelMissing)
    expect(wrapper.find('a').attributes('href')).toBe('https://slm.example/settings/admin/speech')
  })

  it('is silent for a language without an optional model', async () => {
    expect((await mountHint('en')).text()).toBe('')
  })

  it('asks nothing while no language is chosen', async () => {
    await mountHint('')

    expect(get).not.toHaveBeenCalled()
  })
})
