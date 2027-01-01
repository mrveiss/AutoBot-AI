// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24557: the setup page names the skills a preset could not enable, with the reason.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => api }))

import OnboardingWizard from '../OnboardingWizard.vue'

const preset = {
  name: 'starter',
  title: 'Starter',
  description: 'A starter preset',
  agents: [],
  skills: ['web-search'],
  connectors: [],
  system_prompt: 'Help.',
  llm_tier: 'fast',
}
const doctor = {
  hardware: { ram_gb: 16, ram_available_gb: 8, disk_total_gb: 100, disk_free_gb: 50, cpu_cores: 4 },
  services: {},
  recommendation: { llm_tier: 'fast', suggested_preset: 'starter', provider_note: '' },
}
const APPLIED_TEXT = 'Your preset has been applied.'

async function applyWith(applied: Record<string, unknown>) {
  api.post.mockResolvedValue({ data: { applied } })
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  const wrapper = mount(OnboardingWizard, { global: { plugins: [i18n], stubs: { Icon: true } } })
  await flushPromises()
  const press = async (text: string) => {
    await wrapper.findAll('button').find((button) => button.text() === text)!.trigger('click')
    await flushPromises()
  }
  await press('Next')
  await press('Next')
  await press(en.views.onboarding.applyPreset)
  return wrapper
}

describe('OnboardingWizard.vue refused skills', () => {
  beforeEach(() => {
    api.get.mockImplementation(async (url: string) => ({
      data: url.endsWith('/doctor') ? doctor : [preset],
    }))
  })

  it('lists a refused skill with its reason, as text', async () => {
    const reason = '<b>needs a key</b>'
    const wrapper = await applyWith({ skills: [], skills_refused: { 'web-search': reason } })

    const list = wrapper.find('[data-testid="refused-skills"]')
    expect(list.text()).toContain(en.views.onboarding.skillsRefused)
    expect(list.text()).toContain('web-search')
    expect(list.text()).toContain(reason)
    expect(list.find('b').exists()).toBe(false)
    expect(wrapper.text()).not.toContain(APPLIED_TEXT)
  })

  it.each([
    ['nothing is refused', { skills: ['web-search'], skills_refused: {} }],
    ['the answer has no skills_refused', { skills: ['web-search'] }],
  ])('keeps the usual page when %s', async (_case, applied) => {
    const wrapper = await applyWith(applied)

    expect(wrapper.text()).toContain(APPLIED_TEXT)
    expect(wrapper.find('[data-testid="refused-skills"]').exists()).toBe(false)
  })
})
