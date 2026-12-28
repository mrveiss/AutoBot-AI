// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * With no source selected the header starts no run: its buttons are disabled and say why (#23166).
 */
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import AnalyticsHeaderControls from '../AnalyticsHeaderControls.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const { buttons, impact } = en.analytics.codebase

function header(selectedSource: { id: string } | null) {
  return mount(AnalyticsHeaderControls, {
    props: {
      analyzing: false,
      selectedSource: selectedSource as never,
      scanRunnerRunning: false,
      loadingApiEndpoints: false,
      analyzingCodeSmells: false,
      exportingReport: false,
      clearingCache: false,
    },
    // A saved root path is not a source: it must not enable anything.
    attrs: { rootPath: '/repo' },
    global: { plugins: [i18n], stubs: { 'router-link': { template: '<a><slot /></a>' } } },
  })
}

const button = (wrapper: ReturnType<typeof header>, label: string) =>
  wrapper.findAll('button').find((b) => b.text().includes(label))

describe('AnalyticsHeaderControls with no source (#23166)', () => {
  it.each([buttons.indexCodebase, buttons.analyzeAll])('disables "%s" and says why', (label) => {
    const found = button(header(null), label)
    expect(found?.attributes('disabled')).toBeDefined()
    expect(found?.attributes('title')).toBe(impact.needsSource)
  })

  it('offers both buttons once a source is selected', () => {
    const wrapper = header({ id: 'autobot' })
    expect(button(wrapper, buttons.indexCodebase)?.attributes('disabled')).toBeUndefined()
    expect(button(wrapper, buttons.analyzeAll)?.attributes('disabled')).toBeUndefined()
  })
})
