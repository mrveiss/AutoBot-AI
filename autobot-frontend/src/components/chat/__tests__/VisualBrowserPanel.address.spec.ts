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

// A test sets this to keep responses in flight until it releases them.
const flight = vi.hoisted(() => ({ gate: null as Promise<void> | null }))

// Plain functions: the shared setup resets vi.fn implementations between tests.
vi.mock('@/utils/ApiClient', () => ({
  default: {
    call: async (method: string, path: string) => {
      if (method === 'get') return { status: 'connected' }
      await flight.gate
      return {
        url: path.endsWith('/interact') ? 'https://clicked.example/' : 'https://page.example/',
        title: 'Page',
        screenshot: 'shot'
      }
    }
  }
}))

// Mocking the children keeps their UI-library imports out of this test. The screenshot mock emits
// what a click on the page emits, so the panel's own interaction handler runs.
vi.mock('@/components/browser/InteractiveScreenshot.vue', () => ({
  default: {
    emits: ['interact'],
    template: `<button class="page-click" @click="$emit('interact', { action: 'click', params: {} })" />`
  }
}))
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
  const clickPage = async () => {
    await wrapper.get('button.page-click').trigger('click')
    await flushPromises()
  }
  // Starts a step, runs `during` while its response is still in flight, then lets it land.
  const whileInFlight = async (button: string, during: () => Promise<unknown>) => {
    let land = () => {}
    flight.gate = new Promise<void>((resolve) => { land = resolve })
    await wrapper.get(button).trigger('click')
    await during()
    land()
    flight.gate = null
    await flushPromises()
    expect(wrapper.get('.page-title').text()).toBe('Page')
  }
  return {
    input,
    clickPage,
    whileInFlight,
    forward: () => press(en.chat.visualBrowser.forward),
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

  it('shows where a click on the page went over an edit the user walked away from', async () => {
    const { input, walkAwayFrom, reload, clickPage } = await render()
    await reload() // the page is only clickable once there is a screenshot
    await walkAwayFrom('abc')
    await clickPage()
    expect(input.element.value).toBe('https://clicked.example/')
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

  const steps = {
    Back: `button[aria-label="${en.chat.visualBrowser.back}"]`,
    Forward: `button[aria-label="${en.chat.visualBrowser.forward}"]`,
    'a click on the page': 'button.page-click'
  }

  it.each(Object.entries(steps))('keeps an address typed while %s is in flight', async (_step, button) => {
    const { input, reload, walkAwayFrom, whileInFlight } = await render()
    await reload() // the page is only clickable once there is a screenshot
    await whileInFlight(button, () => walkAwayFrom('typed-later.exa'))
    expect(input.element.value).toBe('typed-later.exa')
  })

  it('keeps an address submitted while Back is in flight', async () => {
    const { input, whileInFlight } = await render()
    await whileInFlight(steps.Back, async () => {
      await input.setValue('https://submitted.example/')
      await input.trigger('keydown', { key: 'Enter' })
    })
    expect(input.element.value).toBe('https://submitted.example/')
  })

  it('shows where Forward went over an edit abandoned before the request', async () => {
    const { input, walkAwayFrom, forward } = await render()
    await walkAwayFrom('abc')
    await forward()
    expect(input.element.value).toBe('https://page.example/')
  })
})
