// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * #24187: a page that needs speech recognition says when it is not configured and links to the SLM page;
 * a user who may not change it is told to ask an administrator.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import SpeechRecognitionNotice from '@/components/speech/SpeechRecognitionNotice.vue'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const user = { isAdmin: true }

vi.mock('@/utils/ApiClient', () => ({ default: { get: (path: string) => get(path) } }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => user }))
vi.mock('@/config/ssot-config', () => ({ getSLMAdminUrl: () => 'https://slm.example' }))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

async function mountNotice(props: { showState?: boolean } = {}) {
  const wrapper = mount(SpeechRecognitionNotice, { props, global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('SpeechRecognitionNotice', () => {
  beforeEach(() => {
    user.isAdmin = true
    get.mockReset().mockResolvedValue({ configured: false, external: false })
  })

  it('tells an administrator it is not configured and links to the SLM page', async () => {
    const wrapper = await mountNotice()

    expect(get).toHaveBeenCalledWith('/api/voice/speech-setup/status')
    expect(wrapper.text()).toContain('not configured')
    expect(wrapper.find('a').attributes('href')).toBe('https://slm.example/settings/admin/speech')
  })

  it('tells anybody else to ask an administrator', async () => {
    user.isAdmin = false

    const wrapper = await mountNotice()

    expect(wrapper.find('a').exists()).toBe(false)
    expect(wrapper.text()).toContain('Ask an administrator')
  })

  it('is silent once configured, unless the state is asked for', async () => {
    get.mockResolvedValue({ configured: true, external: true })

    expect((await mountNotice()).text()).toBe('')
    expect((await mountNotice({ showState: true })).text()).toContain('outside AutoBot')
  })

  it('says audio goes to the speech server without saying where that runs', async () => {
    get.mockResolvedValue({ configured: true, external: true, server: true })

    const text = (await mountNotice({ showState: true })).text()

    expect(text).toContain(en.speechRecognition.server)
    expect(text).not.toContain('outside AutoBot')
  })

  it('says the local model is not downloaded and links to the SLM page', async () => {
    get.mockResolvedValue({ configured: true, external: false, local_model_missing: true })

    const wrapper = await mountNotice()

    expect(wrapper.text()).toContain(en.speechRecognition.localModelMissing)
    expect(wrapper.find('a').attributes('href')).toBe('https://slm.example/settings/admin/speech')
  })

  it('tells anybody else to ask an administrator for the missing model', async () => {
    user.isAdmin = false
    get.mockResolvedValue({ configured: true, external: false, local_model_missing: true })

    const wrapper = await mountNotice()

    expect(wrapper.find('a').exists()).toBe(false)
    expect(wrapper.text()).toContain(en.speechRecognition.modelAskAdministrator)
  })

  it('claims nothing when the state cannot be read', async () => {
    get.mockRejectedValue(new Error('offline'))

    expect((await mountNotice()).text()).toBe('')
  })
})

describe('the browser speech setting', () => {
  it('does not say that the recording stays here when a provider may be chosen', () => {
    expect(en.voice.browserSpeech.hint).not.toContain('stays within AutoBot')
    expect(en.voice.browserSpeech.hint).toContain('external provider')
  })
})
