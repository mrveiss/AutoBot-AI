// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #24219: the voice settings offer the browser's recogniser only where an administrator has allowed it. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { browserSpeechChosen, browserSpeechFor, setBrowserSpeechChosen } from '@/composables/browserSpeech'
import VoiceSettingsPanel from '../VoiceSettingsPanel.vue'

const status = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { call: status } }))
vi.mock('@/composables/useVoiceProfiles', () => ({
  useVoiceProfiles: () => ({
    voices: ref([]),
    selectedVoiceId: ref(''),
    personalityVoiceId: ref(null),
    personalityVoiceIds: ref({}),
    loading: ref(false),
    error: ref(null),
    errorKey: ref(null),
    fetchVoices: vi.fn(),
    selectVoice: vi.fn(),
    createVoice: vi.fn(),
    deleteVoice: vi.fn(),
    fetchPersonalityVoice: vi.fn(),
  }),
}))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn() }) }))

async function mountPanel() {
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const wrapper = mount(VoiceSettingsPanel, {
    global: { plugins: [i18n], stubs: { Icon: true, VoiceBundleInfo: true } },
  })
  await flushPromises()
  return wrapper
}

const offer = '[data-testid="browser-speech"]'
const refusal = '[data-testid="browser-speech-not-allowed"]'

describe('VoiceSettingsPanel and the browser\'s recogniser', () => {
  beforeEach(() => {
    status.mockReset()
    browserSpeechFor('ada')
  })
  afterEach(() => {
    setBrowserSpeechChosen(false)
    localStorage.clear()
  })

  it('offers it where it is allowed', async () => {
    status.mockResolvedValue({ browser_recogniser_allowed: true })

    const wrapper = await mountPanel()

    await vi.waitFor(() => expect(wrapper.find(offer).exists()).toBe(true))
    expect(wrapper.find(refusal).exists()).toBe(false)
  })

  it.each([
    ['forbidden', { browser_recogniser_allowed: false }],
    ['an answer without the field', { configured: true, external: false }],
  ])('does not offer it and says why, keeping the saved choice: %s', async (_name, answer) => {
    status.mockResolvedValue(answer)
    setBrowserSpeechChosen(true)

    const wrapper = await mountPanel()

    await vi.waitFor(() => expect(wrapper.find(refusal).text()).toBe(en.voice.browserSpeech.notAllowed))
    expect(wrapper.find(offer).exists()).toBe(false)
    expect(browserSpeechChosen.value).toBe(true)
  })

  it('offers nothing and claims nothing when AutoBot cannot be asked', async () => {
    status.mockRejectedValue(new Error('offline'))

    const wrapper = await mountPanel()
    await vi.waitFor(() => expect(status).toHaveBeenCalled())
    await flushPromises()

    expect(wrapper.find(offer).exists()).toBe(false)
    expect(wrapper.find(refusal).exists()).toBe(false)
  })
})
