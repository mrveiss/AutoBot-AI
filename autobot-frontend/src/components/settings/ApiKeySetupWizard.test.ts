// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** ApiKeySetupWizard (#22630): /secrets is the only credential home; no inline key entry. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const call = vi.fn()
const rawRequest = vi.fn()
vi.mock('@/utils/ApiClient', () => ({
  default: {
    call: (...a: unknown[]) => call(...a),
    rawRequest: (...a: unknown[]) => rawRequest(...a),
  },
}))

import ApiKeySetupWizard from './ApiKeySetupWizard.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const RouterLinkStub = {
  props: ['to'],
  template: '<a class="rl" :href="to"><slot /></a>',
}

async function openKeysStep() {
  const wrapper = mount(ApiKeySetupWizard, {
    props: { modelValue: true },
    global: {
      plugins: [i18n],
      stubs: {
        BaseModal: { template: '<div><slot /><slot name="actions" /></div>' },
        'router-link': RouterLinkStub,
      },
    },
  })
  await wrapper.find('input[type="checkbox"]').setValue(true)
  const next = wrapper.findAll('button').find((b) => b.text().includes('Next'))
  await next!.trigger('click')
  await flushPromises()
  return wrapper
}

describe('ApiKeySetupWizard secrets link (#22630)', () => {
  beforeEach(() => {
    call.mockReset()
    rawRequest.mockReset()
    call.mockResolvedValue({ secrets: [{ name: 'HF_TOKEN' }] })
  })

  it('renders no credential input and links to /secrets', async () => {
    const wrapper = await openKeysStep()
    expect(wrapper.find('input[type="password"]').exists()).toBe(false)
    const hrefs = wrapper.findAll('a.rl').map((a) => a.attributes('href'))
    expect(hrefs).toContain('/secrets')
    expect(hrefs).not.toContain('/settings/secrets')
  })

  it('reads configured names and never posts a secret', async () => {
    const wrapper = await openKeysStep()
    expect(call).toHaveBeenCalledWith('get', '/api/secrets/')
    expect(wrapper.find('.status-ok').exists()).toBe(true)
    expect(rawRequest).not.toHaveBeenCalled()
  })

  it('shows Unknown, not Missing, when the names fail to load', async () => {
    call.mockRejectedValue(new Error('down'))
    const wrapper = await openKeysStep()
    expect(wrapper.find('.status-missing').exists()).toBe(false)
    const done = () => wrapper.findAll('button').find((b) => b.text().includes('Next'))
    await done()!.trigger('click')
    expect(wrapper.text()).toContain('Unknown')
    expect(wrapper.text()).not.toContain('Missing')
  })

  it('counts a key held only in the system vault as configured', async () => {
    call.mockResolvedValue({ secrets: [], system_vault: { available: true, secrets: [{ name: 'HF_TOKEN' }] } })
    const wrapper = await openKeysStep()
    expect(wrapper.find('.status-ok').exists()).toBe(true)
  })

  it('shows Unknown, not Missing, when the system vault could not be listed', async () => {
    call.mockResolvedValue({ secrets: [], system_vault: { available: false, secrets: [] } })
    const wrapper = await openKeysStep()
    await wrapper.findAll('button').find((b) => b.text().includes('Next'))!.trigger('click')
    expect(wrapper.text()).toContain('Unknown')
    expect(wrapper.text()).not.toContain('Missing')
  })

  it('shows a checking state, not Missing, while the lookup is pending', async () => {
    call.mockReturnValue(new Promise(() => {}))
    const wrapper = await openKeysStep()
    await wrapper.findAll('button').find((b) => b.text().includes('Next'))!.trigger('click')
    expect(wrapper.text()).toContain('Checking...')
    expect(wrapper.text()).not.toContain('Missing')
    expect(wrapper.find('.status-missing').exists()).toBe(false)
  })

  it('lets only the newest lookup apply when an older one resolves last', async () => {
    let settleOld: (v: unknown) => void = () => {}
    let settleNew: (v: unknown) => void = () => {}
    call
      .mockReturnValueOnce(new Promise((res) => { settleOld = res }))
      .mockReturnValueOnce(new Promise((res) => { settleNew = res }))
    const wrapper = await openKeysStep()
    const click = (label: string) => wrapper.findAll('button').find((b) => b.text().includes(label))!.trigger('click')
    await click('Back')
    await click('Next')
    settleNew({ secrets: [{ name: 'HF_TOKEN' }] })
    await flushPromises()
    settleOld({ secrets: [] })
    await flushPromises()
    expect(wrapper.find('.status-ok').exists()).toBe(true)
    expect(wrapper.find('[data-testid="names-loading"]').exists()).toBe(false)
  })

  it('Done emits saved and closes the modal', async () => {
    const wrapper = await openKeysStep()
    await wrapper.findAll('button').find((b) => b.text().includes('Next'))!.trigger('click')
    await wrapper.findAll('button').find((b) => b.text().includes('Done'))!.trigger('click')
    expect(wrapper.emitted('saved')).toHaveLength(1)
    expect(wrapper.emitted('update:modelValue')).toEqual([[false]])
  })
})
