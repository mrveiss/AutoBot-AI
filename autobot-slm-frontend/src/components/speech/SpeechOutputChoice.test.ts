// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #23066 - the speech server as speech output: where the text goes, and that nothing is built in. */

import { describe, it, expect, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import SpeechOutputChoice from './SpeechOutputChoice.vue'
import SpeechServerForm from './SpeechServerForm.vue'
import en from '@/locales/en.json'

const saveServer = vi.fn()
const saveOutputServer = vi.fn()

vi.mock('@/composables/useSpeechSetupApi', () => ({
  useSpeechSetupApi: () => ({ saveServer, saveOutputServer }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const words = en.settings.admin.speechRecognitionSettings
const BLANK = { base_url: '', model_id: '', voices: [], default_voice: '', languages: [] }
const SAVED = { base_url: 'http://speech.example:8000', model_id: 'm', voices: ['ada'], default_voice: 'ada', languages: ['lv'] }
const provider = { id: 'openai_compatible', external: true, languages: ['lv'], installed: true, configured: true }

const mountChoice = (server: typeof BLANK | null, configured = true) =>
  mount(SpeechOutputChoice, {
    props: { choice: null, providers: [{ ...provider, configured }], saving: false, server },
    global: { plugins: [i18n] },
  })

const mountForm = () =>
  mount(SpeechServerForm, { props: { direction: 'output', server: BLANK }, global: { plugins: [i18n] } })

describe('SpeechOutputChoice, the speech server', () => {
  it('names the address the text is sent to, and picks nothing', () => {
    const wrapper = mountChoice(SAVED)

    expect(wrapper.text()).toContain('sent to the speech server at http://speech.example:8000.')
    expect(wrapper.text()).toContain('does not know its price')
    expect((wrapper.find('[data-test="output-none"]').element as HTMLInputElement).checked).toBe(true)
  })

  it('says when no server is set up', () => {
    const wrapper = mountChoice(BLANK, false)

    expect(wrapper.find('[data-test="output-unset-openai_compatible"]').text()).toBe(words.output.notSetUp)
  })

  it('says no server is set up to an account that may not see the server either', () => {
    const text = mountChoice(null, false).text()

    expect(text).toContain(words.output.serverUnsetHiddenHint)
    expect(text).not.toContain(words.output.serverUnsetHint)
    expect(text).not.toContain('the speech server an administrator configured')
  })

  it('shows no address to an account that may not see it', () => {
    const text = mountChoice(null).text()

    expect(text).toContain('the speech server an administrator configured')
    expect(text).not.toContain('speech.example')
  })
})

describe('SpeechServerForm, speaking', () => {
  it('saves every field to the speaking server only', async () => {
    saveOutputServer.mockResolvedValue({ choice: null, providers: [] })
    const wrapper = mountForm()

    await wrapper.find('[data-test="output-server-address"]').setValue(SAVED.base_url)
    await wrapper.find('[data-test="output-server-model"]').setValue('m')
    await wrapper.find('[data-test="output-server-voices"]').setValue('ada, bo')
    await wrapper.find('[data-test="output-server-default-voice"]').setValue('bo')
    await wrapper.find('[data-test="output-server-languages"]').setValue('lv, en')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(saveOutputServer).toHaveBeenCalledWith({
      base_url: SAVED.base_url,
      model_id: 'm',
      voices: ['ada', 'bo'],
      default_voice: 'bo',
      languages: ['lv', 'en'],
    })
    expect(saveServer).not.toHaveBeenCalled()
  })

  it('saves nothing of a server given in part', async () => {
    saveOutputServer.mockReset()
    const wrapper = mountForm()

    await wrapper.find('[data-test="output-server-address"]').setValue(SAVED.base_url)
    await wrapper.find('form').trigger('submit')

    expect(wrapper.text()).toContain(words.outputServer.bothNeeded)
    expect(saveOutputServer).not.toHaveBeenCalled()
  })
})
