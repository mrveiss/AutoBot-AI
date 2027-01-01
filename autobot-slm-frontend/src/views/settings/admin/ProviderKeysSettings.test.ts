// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #17813: the provider key status in the SLM: the SLM backend answers for the System vault, the main backend's
// /secrets for its file store. Nothing is written.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/locales/en.json'
import { backendClient } from '@/testing/mockAutobotBackendClient'

const slmGet = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', async (importOriginal) => ({
  ...(await (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal)),
  default: { get: slmGet },
}))

import ProviderKeysSettings from './ProviderKeysSettings.vue'

const L = en.settings.providerKeys
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const vault = (...held: string[]) => ({
  vault_readable: true,
  keys: ['ANTHROPIC_API_KEY', 'HF_TOKEN', 'OPENAI_API_KEY'].map((name) => ({ name, stored: held.includes(name) })),
})
const unreadable = { vault_readable: false, keys: [] }
let wrapper: VueWrapper

async function open() {
  wrapper = mount(ProviderKeysSettings, { global: { plugins: [i18n] } })
  await flushPromises()
}
const at = (id: string) => wrapper.find(`[data-testid="${id}"]`)
const row = (name: string) => at(`provider-key-${name}`).text()

describe('ProviderKeysSettings (#17813)', () => {
  beforeEach(() => {
    backendClient.get.mockReset().mockResolvedValue({ secrets: [] })
    backendClient.post.mockReset()
    slmGet.mockReset().mockResolvedValue(vault())
  })
  afterEach(() => wrapper.unmount())

  it('shows a key in either store as ready, and one in neither as missing', async () => {
    slmGet.mockResolvedValue(vault('OPENAI_API_KEY'))
    backendClient.get.mockResolvedValue({ secrets: [{ name: 'ANTHROPIC_API_KEY' }] })
    await open()
    expect(slmGet).toHaveBeenCalledWith('/secrets/provider-keys/status')
    expect(backendClient.get).toHaveBeenCalledWith('/secrets/')
    expect(row('OPENAI_API_KEY')).toContain(L.statusReady)
    expect(row('ANTHROPIC_API_KEY')).toContain(L.statusReady)
    expect(row('HF_TOKEN')).toContain(L.statusMissing)
    expect(at('provider-key-HF_TOKEN').findAll('a')[1]!.attributes('href')).toMatch(/\/secrets$/)
    expect(backendClient.post).not.toHaveBeenCalled()
  })

  it('an answer without a list of secrets is unknown, not missing', async () => {
    backendClient.get.mockResolvedValue({})
    await open()
    expect(row('HF_TOKEN')).toContain(L.statusUnknown)
    expect(row('HF_TOKEN')).not.toContain(L.statusMissing)
  })

  it('an optional key in neither store is skipped, not missing', async () => {
    await open()
    expect(row('ANTHROPIC_API_KEY')).toContain(L.statusSkipped)
    expect(at('provider-keys-vault-unread').exists()).toBe(false)
  })

  it('a vault that cannot be read makes an unlisted key unknown, until a retry reads it', async () => {
    slmGet.mockResolvedValueOnce(unreadable)
    backendClient.get.mockResolvedValue({ secrets: [{ name: 'OPENAI_API_KEY' }] })
    await open()
    expect(row('OPENAI_API_KEY')).toContain(L.statusReady)
    expect(row('HF_TOKEN')).toContain(L.statusUnknown)
    expect(row('HF_TOKEN')).not.toContain(L.statusMissing)
    await at('provider-keys-vault-retry').trigger('click')
    await flushPromises()
    expect(row('HF_TOKEN')).toContain(L.statusMissing)
  })

  it('a file store that cannot be read is an error with a retry, not "missing"', async () => {
    backendClient.get.mockRejectedValueOnce(HttpError.withDetail(503, 'Error', 'store unreadable'))
    await open()
    expect(at('provider-keys-failed').text()).toContain('store unreadable')
    expect(row('HF_TOKEN')).toContain(L.statusUnknown)
    await at('provider-keys-retry').trigger('click')
    await flushPromises()
    expect(row('HF_TOKEN')).toContain(L.statusMissing)
  })
})
