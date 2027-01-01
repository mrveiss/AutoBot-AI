// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #24219: the switch for the browser's own recogniser is off unless saved, and Save sends it to AutoBot. */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import SpeechRecognitionSettings from './SpeechRecognitionSettings.vue'
import en from '@/locales/en.json'

const get = vi.fn()
const put = vi.fn()

vi.mock('@/utils/ApiClient', () => ({
  default: { get: (path: string) => get(path), put: (path: string, body: unknown) => put(path, body) },
}))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function mountView() {
  const wrapper = mount(SpeechRecognitionSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

const toggle = (wrapper: Awaited<ReturnType<typeof mountView>>) =>
  wrapper.find<HTMLInputElement>('[data-test="allow-browser"]')

describe('SpeechRecognitionSettings, the browser\'s own recogniser', () => {
  beforeEach(() => {
    get.mockReset().mockResolvedValue({ choice: 'local', providers: [] })
    put.mockReset().mockResolvedValue({ choice: 'local', providers: [], browser_recogniser_allowed: true })
  })

  it('is off when the saved settings do not have it', async () => {
    expect(toggle(await mountView()).element.checked).toBe(false)
  })

  it('shows the saved answer', async () => {
    get.mockResolvedValue({ choice: 'local', providers: [], browser_recogniser_allowed: true })

    expect(toggle(await mountView()).element.checked).toBe(true)
  })

  it('is saved with the recognition choice', async () => {
    const wrapper = await mountView()

    await toggle(wrapper).setValue(true)
    expect(put).not.toHaveBeenCalled()
    await wrapper.find('[data-test="save"]').trigger('click')
    await flushPromises()

    expect(put).toHaveBeenCalledWith('/voice/speech-setup/choice', { choice: 'local', browser_recogniser_allowed: true })
    expect(toggle(wrapper).element.checked).toBe(true)
  })
})
