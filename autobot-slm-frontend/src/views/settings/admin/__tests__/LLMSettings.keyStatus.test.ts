// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** The LLM settings page says for each provider whether an API key is stored (#17858). */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import LLMSettings from '../LLMSettings.vue'

const llm = { getConfig: vi.fn() }
vi.mock('@/composables/useLlmConfigApi', () => ({ useLlmConfigApi: () => llm }))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })

async function pageWith(provider: Record<string, unknown>): Promise<string> {
  const saved = { name: 'openai', enabled: true, endpoint: 'https://api.example.com/v1', model: '', temperature: 0.7 }
  llm.getConfig.mockResolvedValue({ config: { active_provider: 'ollama', providers: [{ ...saved, ...provider }] } })
  const wrapper = mount(LLMSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper.text()
}

describe('LLMSettings API key status', () => {
  beforeEach(() => {
    llm.getConfig.mockReset()
  })

  it('says a stored key is stored', async () => {
    expect(await pageWith({ api_key_set: true })).toMatch(/API key:\s*Stored/)
  })

  it('says when no key is set', async () => {
    expect(await pageWith({ api_key_set: false })).toMatch(/API key:\s*Not set/)
  })
})
