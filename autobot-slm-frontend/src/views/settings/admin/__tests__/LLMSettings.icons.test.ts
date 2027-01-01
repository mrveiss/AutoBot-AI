// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24451: the LLM settings page draws its icons and its empty state with the kit's components.

import { describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseSpinner, EmptyState, ICONS } from '@autobot/ui'
import en from '@/locales/en.json'
import LLMSettings from '../LLMSettings.vue'

const llm = { getConfig: vi.fn() }
vi.mock('@/composables/useLlmConfigApi', () => ({ useLlmConfigApi: () => llm }))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })

async function page(config: Record<string, unknown>) {
  llm.getConfig.mockResolvedValue({ config: { providers: [], gpu_models: [], cpu_models: [], ...config } })
  const wrapper = mount(LLMSettings, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('LLMSettings icons (#24451)', () => {
  it('names the refresh button, which holds only the shared refresh icon', async () => {
    const button = (await page({})).get('button[title="Refresh"]')
    expect(button.get('svg.icon path').attributes('d')).toBe(ICONS.refresh)
    expect(button.text()).toBe('')
  })

  it('names each remove-model button, which holds only the shared cross', async () => {
    const wrapper = await page({ gpu_models: ['a'], cpu_models: ['b'] })
    await wrapper.findAll('button').find((b) => b.text() === 'Models')!.trigger('click')
    const crosses = wrapper.findAll('button[title="Remove"] svg.icon path').map((p) => p.attributes('d'))
    expect(crosses).toEqual([ICONS.times, ICONS.times])
  })
})

describe('LLMSettings empty state (#24451)', () => {
  it("shows the kit's EmptyState with a large icon while no provider is configured", async () => {
    const empty = (await page({})).getComponent(EmptyState)
    expect(empty.get('svg.icon').classes()).toContain('icon-2xl')
    expect(empty.get('svg.icon path').attributes('d')).toBe(ICONS.desktop)
    expect(empty.text()).toContain('No providers configured')
    expect(empty.text()).toContain('Add an LLM provider to get started.')
  })

  it('shows none once a provider exists', async () => {
    const provider = { name: 'openai', enabled: true, endpoint: '', model: '', temperature: 0.7 }
    expect((await page({ providers: [provider] })).findComponent(EmptyState).exists()).toBe(false)
  })
})

describe('LLMSettings loading (#24451)', () => {
  it('shows a large, labelled BaseSpinner until the configuration is read', async () => {
    llm.getConfig.mockReturnValue(new Promise(() => {}))
    const wrapper = mount(LLMSettings, { global: { plugins: [i18n] } })
    await flushPromises()
    const spinner = wrapper.getComponent(BaseSpinner)
    expect(spinner.classes()).toContain('aui-spinner--lg')
    expect(spinner.text()).toBe(en.settings.admin.configDefaultsSettings.loading)
  })

  it('shows none once it is read', async () => {
    expect((await page({})).findComponent(BaseSpinner).exists()).toBe(false)
  })
})
