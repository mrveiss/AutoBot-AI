// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// VisualBrowserPanel address bar (#22142): Reload shows the page's URL, but never over one the user is typing.
import { describe, it, expect, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import VisualBrowserPanel from '../VisualBrowserPanel.vue'

// Plain functions: the shared setup resets vi.fn implementations between tests.
vi.mock('@/utils/ApiClient', () => ({
  default: {
    get: async () => ({ status: 'connected' }),
    post: async () => ({ url: 'https://page.example/', title: 'Page' })
  }
}))

// Neither child matters to the address bar; mocking them keeps their UI-library imports out of this test.
vi.mock('@/components/browser/InteractiveScreenshot.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/components/vision/GUIAutomationControls.vue', () => ({ default: { template: '<div />' } }))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

async function render() {
  const wrapper = mount(VisualBrowserPanel, {
    global: { plugins: [i18n], stubs: { Icon: true } }
  })
  await flushPromises()
  const input = wrapper.get<HTMLInputElement>('input.url-input')
  const reload = async () => {
    await wrapper.get(`button[aria-label="${en.chat.visualBrowser.reload}"]`).trigger('click')
    await flushPromises()
    expect(wrapper.get('.page-title').text()).toBe('Page') // the reload really ran
  }
  return { input, reload }
}

describe('VisualBrowserPanel address bar', () => {
  it('shows the page URL after a reload when the field was not touched', async () => {
    const { input, reload } = await render()
    await reload()
    expect(input.element.value).toBe('https://page.example/')
  })

  it('keeps a typed address after the field lost focus', async () => {
    const { input, reload } = await render()
    await input.trigger('focus')
    await input.setValue('half-typed.exa')
    await input.trigger('blur')
    await reload()
    expect(input.element.value).toBe('half-typed.exa')
  })

  it('leaves a focused field alone', async () => {
    const { input, reload } = await render()
    const before = input.element.value
    await input.trigger('focus')
    await reload()
    expect(input.element.value).toBe(before)
  })
})
