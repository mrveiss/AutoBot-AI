// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #16326: the override form sends the audio rates, and sends an emptied field as not given.
import { describe, it, expect, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (k: string) => k, locale: { value: 'en' } }),
}))

const setOverride = vi.hoisted(() => vi.fn())
vi.mock('@/composables/useAdminPricingApi', () => ({
  useAdminPricingApi: () => ({
    fetchStatus: async () => ({}),
    refreshNow: vi.fn(),
    setOverride,
    deleteOverride: vi.fn(),
  }),
}))

import AdminPricingView from '../AdminPricingView.vue'

describe('AdminPricingView override form', () => {
  it('has the three audio rates and sends them', async () => {
    const wrapper = mount(AdminPricingView, { global: { stubs: { Icon: true } } })
    await flushPromises()
    await wrapper.get('.section-header button').trigger('click')
    const fields = wrapper.findAll('.override-form input')
    await fields[0].setValue('openai')
    await fields[1].setValue('gpt-realtime-2')
    // provider, model, input, output, cache read, cache write, then audio input, output, cached
    expect(fields).toHaveLength(9)
    // input, output and the two audio rates must be above zero; a cache rate may be zero
    expect([2, 3, 4, 5, 6, 7, 8].map((i) => fields[i].attributes('min'))).toEqual(
      ['0.01', '0.01', '0', '0', '0.01', '0.01', '0'])
    await fields[6].setValue('32')
    await fields[7].setValue('64')
    await fields[8].setValue('')
    await wrapper.get('.override-form').trigger('submit')
    await flushPromises()

    expect(setOverride).toHaveBeenCalledWith('openai', 'gpt-realtime-2', expect.objectContaining({
      audio_input_per_1m: 32, audio_output_per_1m: 64, audio_cache_read_per_1m: null,
    }))
  })
})
