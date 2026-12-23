// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// VisualBrowserPanel address bar (#22142): page responses show the page's URL, never over one the user
// is typing. An edit the user walked away from survives a reload only, and Escape drops it.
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
  const press = async (label: string) => {
    await wrapper.get(`button[aria-label="${label}"]`).trigger('click')
    await flushPromises()
    expect(wrapper.get('.page-title').text()).toBe('Page') // the step really ran
  }
  const walkAwayFrom = async (typed: string) => {
    await input.trigger('focus')
    await input.setValue(typed)
    await input.trigger('blur')
  }
  return {
    input,
    walkAwayFrom,
    reload: () => press(en.chat.visualBrowser.reload),
    back: () => press(en.chat.visualBrowser.back)
  }
}

describe('VisualBrowserPanel address bar', () => {
  it('shows the page URL after a reload when the field was not touched', async () => {
    const { input, reload } = await render()
    await reload()
    expect(input.element.value).toBe('https://page.example/')
  })

  it('keeps a typed address after the field lost focus', async () => {
    const { input, walkAwayFrom, reload } = await render()
    await walkAwayFrom('half-typed.exa')
    await reload()
    expect(input.element.value).toBe('half-typed.exa')
  })

  it('shows where Back went over an edit the user walked away from', async () => {
    const { input, walkAwayFrom, back } = await render()
    await walkAwayFrom('abc')
    await back()
    expect(input.element.value).toBe('https://page.example/')
  })

  it('leaves a focused field alone', async () => {
    const { input, reload } = await render()
    const before = input.element.value
    await input.trigger('focus')
    await reload()
    expect(input.element.value).toBe(before)
  })

  it('gives the field back to the page on Escape', async () => {
    const { input, reload } = await render()
    await reload()
    await input.trigger('focus')
    await input.setValue('abc')
    await input.trigger('keydown', { key: 'Escape' })
    expect(input.element.value).toBe('https://page.example/')
  })
})
