// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #24187 - the wizard offers the speech recognition choice and lets it be skipped. */

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import SpeechRecognitionStep from './SpeechRecognitionStep.vue'
import en from '@/locales/en.json'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const mountStep = () =>
  mount(SpeechRecognitionStep, {
    global: { plugins: [i18n], stubs: { SpeechRecognitionSettings: { template: '<div data-test="page" />' } } },
  })

describe('SpeechRecognitionStep', () => {
  it('offers the choice and opens the page only when asked', async () => {
    const wrapper = mountStep()
    expect(wrapper.find('[data-test="page"]').exists()).toBe(false)

    await wrapper.find('[data-test="speech-setup"]').trigger('click')

    expect(wrapper.find('[data-test="page"]').exists()).toBe(true)
  })

  it('can be skipped, and says where to set it later', async () => {
    const wrapper = mountStep()

    await wrapper.find('[data-test="speech-skip"]').trigger('click')

    expect(wrapper.find('[data-test="page"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('Settings, Admin, Speech')
  })
})
