// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** The Secrets page says why an action was refused, from the kit HttpError the client throws (#23988, #21900). */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/locales/en.json'

const api = {
  listSecrets: vi.fn(),
  createSecret: vi.fn(),
  updateSecret: vi.fn(),
  deleteSecret: vi.fn(),
  applySecret: vi.fn(),
  getDependentRolesMapping: vi.fn(),
}
vi.mock('@/composables/useSecretsApi', () => ({ useSecretsApi: () => api }))
vi.mock('vue-router', () => ({ useRoute: () => ({ query: {} }) }))

import SecretsSettings from './SecretsSettings.vue'

const T = en.settings.admin.secretsSettings
const KEY = 'hf_token' // a key NAME
const ROLE = 'tts-worker'
const ROW = { id: 1, key: KEY, category: 'system', description: '', updated_at: null }

/** The refusal as the server sends it: a code and a fixed text, no name. */
const refusal = (status: number, code: string) =>
  new HttpError(status, 'status text', { detail: { code, message: 'Fixed text' } })
const sentence = (text: string) => text.replace('{key}', KEY).replace('{roles}', ROLE)

async function page(): Promise<VueWrapper> {
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const wrapper = mount(SecretsSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

async function click(wrapper: VueWrapper, label: string): Promise<void> {
  await wrapper.findAll('button').find((b) => b.text() === label)!.trigger('click')
  await flushPromises()
}

async function add(wrapper: VueWrapper): Promise<void> {
  await click(wrapper, T.addSecret)
  await wrapper.find(`input[placeholder="${T.placeholderKey}"]`).setValue(KEY)
  await wrapper.find(`input[placeholder="${T.placeholderValue}"]`).setValue('v')
  await click(wrapper, T.createSecret)
}

async function change(wrapper: VueWrapper): Promise<void> {
  await click(wrapper, T.update)
  await wrapper.find(`input[placeholder="${T.placeholderNewValue}"]`).setValue('v')
  await click(wrapper, T.save)
}

const remove = (wrapper: VueWrapper) => click(wrapper, T.delete)
const apply = (wrapper: VueWrapper) => click(wrapper, T.applyToServices)

describe('SecretsSettings refusals', () => {
  beforeEach(() => {
    Object.values(api).forEach((call) => call.mockReset())
    api.listSecrets.mockResolvedValue([ROW])
    api.getDependentRolesMapping.mockResolvedValue({ mapping: { [KEY]: [ROLE] } })
    vi.stubGlobal('confirm', () => true)
  })

  it.each([
    ['add', add, api.createSecret, 409, 'secret_exists', T.refusedExists],
    ['add', add, api.createSecret, 409, 'secret_set_in_configuration', T.refusedSetInConfiguration],
    ['change', change, api.updateSecret, 409, 'secret_set_in_configuration', T.refusedSetInConfiguration],
    ['change', change, api.updateSecret, 404, 'secret_not_found', T.refusedNotFound],
    ['change', change, api.updateSecret, 409, 'secret_changed_meanwhile', T.refusedChanged],
    ['delete', remove, api.deleteSecret, 404, 'secret_not_found', T.refusedNotFound],
    ['apply', apply, api.applySecret, 422, 'secret_not_applicable', T.refusedNotApplicable],
    ['apply', apply, api.applySecret, 404, 'no_node_uses_secret', T.refusedNoNode],
  ])('%s refused with its code says what happened', async (_name, act, call, status, code, text) => {
    call.mockRejectedValue(refusal(status, code))
    const wrapper = await page()
    await act(wrapper)
    expect(wrapper.text()).toContain(sentence(text))
    expect(wrapper.text()).not.toContain('Fixed text')
  })

  it.each([
    ['delete', remove, api.deleteSecret, 404, 'secret_not_found', T.refusedNotFound],
    ['add', add, api.createSecret, 409, 'secret_exists', T.refusedExists],
    ['change', change, api.updateSecret, 409, 'secret_changed_meanwhile', T.refusedChanged],
  ])('%s reads the list again after a refusal that proves it out of date', async (_name, act, call, status, code, text) => {
    call.mockRejectedValue(refusal(status, code))
    const wrapper = await page()
    api.listSecrets.mockResolvedValue([])
    await act(wrapper)
    expect(wrapper.text()).toContain(T.noSecretsConfigured)
    expect(wrapper.text()).toContain(sentence(text))
  })

  it.each([
    ['a lost connection', new TypeError('Failed to fetch')],
    ['a timeout', new Error('Request timeout after 30000ms')],
    ['a gateway timeout', new HttpError(504, 'Gateway Timeout')],
  ])('after %s it says the server may still be working, not that the action failed', async (_name, failure) => {
    api.applySecret.mockRejectedValue(failure)
    const wrapper = await page()
    await apply(wrapper)
    expect(wrapper.text()).toContain(sentence(T.noAnswer))
    expect(wrapper.text()).not.toContain(failure.message)
    expect(api.listSecrets).toHaveBeenCalledTimes(2) // the action may have been carried out
  })

  it('names the key that was sent, not the one typed while the request ran', async () => {
    let refuse: (reason: unknown) => void = () => undefined
    api.createSecret.mockReturnValue(new Promise((_resolve, reject) => { refuse = reject }))
    const wrapper = await page()
    await add(wrapper)
    await wrapper.find(`input[placeholder="${T.placeholderKey}"]`).setValue('typed_later')
    refuse(refusal(409, 'secret_exists'))
    await flushPromises()
    expect(wrapper.text()).toContain(sentence(T.refusedExists))
  })

  it('sends a delete once, however often it is clicked', async () => {
    api.deleteSecret.mockReturnValue(new Promise(() => undefined))
    const wrapper = await page()
    await remove(wrapper)
    await remove(wrapper)
    expect(api.deleteSecret).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['add', add, api.createSecret, 422, 'HuggingFace rejected this token (401)'],
    ['change', change, api.updateSecret, 503, 'refusing writes while a root-key rotation is in progress'],
    ['delete', remove, api.deleteSecret, 503, 'an earlier copy of the secret could not be removed; retry'],
  ])('%s shows a specific text of the server as it is', async (_name, act, call, status, detail) => {
    call.mockRejectedValue(new HttpError(status, 'status text', { detail }))
    const wrapper = await page()
    await act(wrapper)
    expect(wrapper.text()).toContain(detail)
  })

  it.each([
    ['add', add, api.createSecret, T.failedToCreateSecret],
    ['change', change, api.updateSecret, T.failedToUpdateSecret],
    ['delete', remove, api.deleteSecret, T.failedToDeleteSecret],
    ['apply', apply, api.applySecret, T.failedToApply],
  ])('%s falls back to its own text for a code the page does not know', async (_name, act, call, text) => {
    call.mockRejectedValue(refusal(409, 'something_new'))
    const wrapper = await page()
    await act(wrapper)
    expect(wrapper.text()).toContain(text)
  })

  it('shows the reason when the list cannot be read', async () => {
    api.listSecrets.mockRejectedValue(new HttpError(403, 'Forbidden', { detail: 'Permission required' }))
    expect((await page()).text()).toContain('Permission required')
  })
})
