// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #17815: the model pricing page in the SLM, against the main backend's /admin/pricing routes.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/locales/en.json'
import { backendClient } from '@/testing/mockAutobotBackendClient'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

import PricingSettings from './PricingSettings.vue'

const L = en.settings.pricing
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const STATUS = { providers: { litellm: { last_attempt_at: null, last_refresh_at: null, success: false, model_count: 7 } } }
let wrapper: VueWrapper

async function open() {
  wrapper = mount(PricingSettings, { global: { plugins: [i18n] } })
  await flushPromises()
}
const at = (id: string) => wrapper.find(`[data-testid="${id}"]`)
const field = (name: string) => wrapper.get(`input[name="${name}"]`)

async function fillOverride() {
  await at('pricing-override-toggle').trigger('click')
  await field('provider').setValue('open ai')
  await field('model').setValue('m1')
  await field('input').setValue('0.075')
  await field('output').setValue('2')
  await at('pricing-override-form').trigger('submit')
  await flushPromises()
}

describe('PricingSettings (#17815)', () => {
  beforeEach(() => {
    backendClient.get.mockResolvedValue(STATUS)
  })
  afterEach(() => wrapper.unmount())

  it('shows each price source and refreshes on demand', async () => {
    backendClient.post.mockResolvedValue({ written: 5, indexed: 4 })
    await open()
    expect(backendClient.get).toHaveBeenCalledWith('/admin/pricing/status')
    for (const text of ['litellm', L.statusFailed, L.never, '7']) expect(wrapper.text()).toContain(text)
    await at('pricing-refresh').trigger('click')
    await flushPromises()
    expect(backendClient.post).toHaveBeenCalledWith('/admin/pricing/refresh')
    await vi.waitFor(() => expect(wrapper.text()).toContain('5 written, 4 indexed'))
  })

  it('a status that cannot be read is an error, not "no data yet"', async () => {
    backendClient.get.mockRejectedValue(HttpError.withDetail(500, 'Error', 'redis is down'))
    await open()
    await vi.waitFor(() => expect(at('pricing-failed').text()).toContain('redis is down'))
    expect(wrapper.text()).not.toContain(L.empty)
  })

  it('leaves an empty cache price out of the override, which the backend refuses as null', async () => {
    backendClient.put.mockResolvedValue({ stored: true })
    await open()
    await fillOverride()
    expect(backendClient.put).toHaveBeenCalledWith('/admin/pricing/open%20ai/m1', { input_per_1m: 0.075, output_per_1m: 2 })
    expect(at('pricing-override-form').exists()).toBe(false)
  })

  it('keeps the form and says so when the override was not stored', async () => {
    backendClient.put.mockResolvedValue({ stored: false })
    await open()
    await fillOverride()
    await vi.waitFor(() => expect(wrapper.text()).toContain(L.overrideFailed))
    expect(at('pricing-override-form').exists()).toBe(true)
  })

  it('says when there was no override to remove', async () => {
    backendClient.delete.mockResolvedValue({ deleted: false })
    await open()
    await field('removeProvider').setValue('anthropic')
    await field('removeModel').setValue('m2')
    await at('pricing-remove-form').trigger('submit')
    await flushPromises()
    expect(backendClient.delete).toHaveBeenCalledWith('/admin/pricing/anthropic/m2')
    await vi.waitFor(() => expect(wrapper.text()).toContain(L.overrideNotFound))
  })
})
