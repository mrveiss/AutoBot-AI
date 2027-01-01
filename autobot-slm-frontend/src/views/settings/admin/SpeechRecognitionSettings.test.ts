// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #24187 - the speech recognition page: an unconfigured install is shown as such with no engine
 * preselected, every option says whether audio leaves AutoBot, only Save stores a choice, and a
 * model (its size and licence on screen) is downloaded only by a click.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import SpeechRecognitionSettings from './SpeechRecognitionSettings.vue'
import en from '@/locales/en.json'

const getSetup = vi.fn()
const saveChoice = vi.fn()
const saveOutputChoice = vi.fn()
const listModels = vi.fn()
const downloadModel = vi.fn()
const stopDownload = vi.fn()
const removeModel = vi.fn()
const saveServer = vi.fn()
const getServer = vi.fn()

vi.mock('@/composables/useSpeechSetupApi', () => ({
  useSpeechSetupApi: () => ({ getSetup, saveChoice, saveOutputChoice, getServer, saveServer, listModels, downloadModel, stopDownload, removeModel }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const PROVIDERS = [{ id: 'acme', name: 'Acme Speech', configured: false, languages: ['en'] }]
const MODEL = {
  model_id: 'org/model',
  language: 'lv',
  license: 'Apache-2.0',
  size_bytes: 1000,
  state: 'not_installed',
  done_bytes: 0,
  error: '',
}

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
    listModels.mockReset().mockResolvedValue({ supported: true, cache_writable: true, free_bytes: 5000, models: [MODEL] })
    downloadModel.mockReset().mockResolvedValue(undefined)
    stopDownload.mockReset()
    removeModel.mockReset().mockResolvedValue(undefined)
    getServer.mockReset().mockResolvedValue({ base_url: '', model_id: '' })
    saveServer.mockReset()
    vi.unstubAllGlobals()
  })

  it('shows an unconfigured install as not configured, saves and downloads nothing', async () => {
    const wrapper = await mountView()

    expect(checked(wrapper).map((r) => r.attributes('data-test'))).toEqual(['choice-none'])
    expect(wrapper.find('[data-test="save"]').attributes('disabled')).toBeDefined()
    expect(saveChoice).not.toHaveBeenCalled()
    expect(downloadModel).not.toHaveBeenCalled()
  })

  it('says for each option whether audio leaves AutoBot', async () => {
    const text = (await mountView()).text()

    expect(text).toContain('audio stays on AutoBot')
    expect(text).toContain('Audio is sent to Acme Speech')
    expect(text).toContain('No key is stored')
  })

  it('names the speech server by its address and saves it without choosing it', async () => {
    const server = { base_url: 'http://speech.example:8000', model_id: 'm' }
    const providers = [{ id: 'openai_compatible', name: 'Speech server', configured: true, languages: [] }]
    getSetup.mockResolvedValue({ choice: 'local', providers })
    getServer.mockResolvedValue(server)
    saveServer.mockResolvedValue({ choice: 'local', providers })
    const wrapper = await mountView()

    expect(wrapper.text()).toContain('Audio is sent to the speech server at http://speech.example:8000.')
    await wrapper.find('[data-test="server-model"]').setValue('n')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(saveServer).toHaveBeenCalledWith({ base_url: server.base_url, model_id: 'n' })
    expect(saveChoice).not.toHaveBeenCalled()
  })

  it('shows no address and no form to an account that may not change it', async () => {
    getSetup.mockResolvedValue({
      choice: 'local',
      providers: [{ id: 'openai_compatible', name: 'Speech server', configured: true, languages: [] }],
    })
    getServer.mockRejectedValue(new HttpError(403, 'Forbidden', { detail: 'no' }))

    const wrapper = await mountView()

    expect(wrapper.text()).toContain(en.settings.admin.speechRecognitionSettings.serverHiddenHint)
    expect(wrapper.find('[data-test="server-address"]').exists()).toBe(false)
  })

  it('says in words why a server is not saved', async () => {
    const wrapper = await mountView()
    const words = en.settings.admin.speechRecognitionSettings.server

    await wrapper.find('[data-test="server-address"]').setValue('http://speech.example')
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain(words.bothNeeded)
    expect(saveServer).not.toHaveBeenCalled()

    saveServer.mockRejectedValue(new HttpError(422, 'Unprocessable', { detail: 'speech_server_needs_https' }))
    await wrapper.find('[data-test="server-model"]').setValue('m')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain(words.needsHttps)
    expect(wrapper.text()).not.toContain('speech_server_needs_https')
  })

  it('stores the picked choice only on Save, and not configured as null', async () => {
    getSetup.mockResolvedValue({ choice: 'local', providers: PROVIDERS })
    const wrapper = await mountView()

    await wrapper.find('[data-test="choice-none"]').setValue(true)
    expect(saveChoice).not.toHaveBeenCalled()
    await wrapper.find('[data-test="save"]').trigger('click')

    expect(saveChoice).toHaveBeenCalledWith(null)
  })

  it('shows size and licence, and downloads on a click', async () => {
    const wrapper = await mountView()

    expect(wrapper.text()).toContain('licence Apache-2.0')
    await wrapper.find('[data-test="download"]').trigger('click')
    await flushPromises()

    expect(downloadModel).toHaveBeenCalledWith('org/model')
  })

  it('removes only after a confirmation that names the model and its size', async () => {
    listModels.mockResolvedValue({
      supported: true,
      cache_writable: true,
      free_bytes: 5000,
      models: [{ ...MODEL, state: 'installed' }],
    })
    const ask = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true)
    vi.stubGlobal('confirm', ask)
    const wrapper = await mountView()

    await wrapper.find('[data-test="remove"]').trigger('click')
    expect(removeModel).not.toHaveBeenCalled()
    await wrapper.find('[data-test="remove"]').trigger('click')
    await flushPromises()

    expect(ask.mock.calls[0][0]).toContain('org/model')
    expect(ask.mock.calls[0][0]).toMatch(/\(.*\d.*\)/)
    expect(removeModel).toHaveBeenCalledWith('org/model')
  })

  it('offers no removal of a model that is not there', async () => {
    const wrapper = await mountView()

    expect(wrapper.find('[data-test="remove"]').exists()).toBe(false)
  })

  it('says why an account may not download, in the server words', async () => {
    downloadModel.mockRejectedValue(new HttpError(403, 'Forbidden', { detail: 'This sign-in has no account.' }))
    const wrapper = await mountView()

    await wrapper.find('[data-test="download"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-test="refusal"]').text()).toBe('This sign-in has no account.')
  })
})

describe('SpeechRecognitionSettings on a server without the model list', () => {
  it('says so once and does not ask again', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] }) // flushPromises needs setImmediate
    getSetup.mockReset().mockResolvedValue({ choice: null, providers: PROVIDERS })
    listModels.mockReset().mockRejectedValue(new HttpError(404, 'Not Found'))

    const wrapper = await mountView()
    await vi.advanceTimersByTimeAsync(60000)

    expect(wrapper.find('[data-test="models-unsupported"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="models-unread"]').exists()).toBe(false)
    expect(listModels).toHaveBeenCalledTimes(1)
    vi.useRealTimers()
  })
})

describe('SpeechRecognitionSettings, speech output', () => {
  const OUTPUT = { output_choice: null, output_providers: [{ id: 'local', external: false, languages: ['en'] }] }

  beforeEach(() => {
    getSetup.mockReset().mockResolvedValue({ choice: null, providers: PROVIDERS, ...OUTPUT })
    saveOutputChoice.mockReset().mockResolvedValue({ choice: null, providers: PROVIDERS, ...OUTPUT, output_choice: 'local' })
    saveChoice.mockReset()
    listModels.mockReset().mockResolvedValue({ supported: true, cache_writable: true, free_bytes: 5000, models: [] })
  })

  it('preselects nothing, and stores who speaks only on Save', async () => {
    const wrapper = await mountView()

    expect((wrapper.find('[data-test="output-none"]').element as HTMLInputElement).checked).toBe(true)
    await wrapper.find('[data-test="output-local"]').setValue(true)
    expect(saveOutputChoice).not.toHaveBeenCalled()
    await wrapper.find('[data-test="output-save"]').trigger('click')
    await flushPromises()

    expect(saveOutputChoice).toHaveBeenCalledWith('local')
    expect(saveChoice).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('Speech output saved.')
  })

  it('says when what the offline engine needs is not on the server', async () => {
    const providers = [...OUTPUT.output_providers, { id: 'offline', external: false, languages: ['en'], installed: false }]
    getSetup.mockResolvedValue({ choice: null, providers: PROVIDERS, output_choice: null, output_providers: providers })

    const wrapper = await mountView()

    expect(wrapper.find('[data-test="output-missing-offline"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="output-missing-local"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('Offline engine on AutoBot')
  })

  it('shows no output choice for a backend that offers none', async () => {
    getSetup.mockResolvedValue({ choice: null, providers: PROVIDERS })

    expect((await mountView()).find('[data-test="output-none"]').exists()).toBe(false)
  })
})
