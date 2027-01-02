// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #18432: the company's default time zone in Company settings.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const put = vi.fn()
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, put }) }))

import CompanyTimezoneCard from '../CompanyTimezoneCard.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

async function mountCard() {
  const wrapper = mount(CompanyTimezoneCard, { props: { companyId: 'c1' }, global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('CompanyTimezoneCard', () => {
  beforeEach(() => {
    get.mockReset()
    put.mockReset()
    put.mockResolvedValue({})
  })

  it('lets the owner pick and save a zone', async () => {
    get.mockResolvedValue({ timezone: 'UTC', can_edit: true })
    const wrapper = await mountCard()
    await wrapper.find('select').setValue('Europe/Riga')
    await wrapper.find('button').trigger('click')
    await flushPromises()
    expect(put).toHaveBeenCalledWith('/api/llc/companies/c1/timezone', { timezone: 'Europe/Riga' })
  })

  it('shows the zone to anyone else without a way to change it', async () => {
    get.mockResolvedValue({ timezone: 'Europe/Riga', can_edit: false })
    const wrapper = await mountCard()
    expect((wrapper.find('select').element as HTMLSelectElement).value).toBe('Europe/Riga')
    expect(wrapper.find('select').attributes('disabled')).toBeDefined()
    expect(wrapper.find('button').exists()).toBe(false)
  })
})
