// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// The error list on the kit table (#14778): an error opens with a button, and errors that did not
// load never read as "No errors found".

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'

const api = {
  getErrorStatistics: vi.fn(),
  getRecentErrors: vi.fn(),
  getErrorCategories: vi.fn(),
  getErrorComponents: vi.fn(),
}
vi.mock('@/composables/useSlmApi', () => ({ useSlmApi: () => api }))

import ErrorMonitor from './ErrorMonitor.vue'

const T = en.monitoring.errorMonitor
const ROW = {
  event_id: 'e1', node_id: 'n1', hostname: 'node-a', event_type: 'service', severity: 'critical',
  message: 'disk almost full', timestamp: '2026-12-01T00:00:00Z', resolved: false,
}
const STATS = {
  total_errors: 1, errors_24h: 1, errors_7d: 1, errors_30d: 1, resolved_count: 0, unresolved_count: 1,
  error_rate_per_hour: 0, trend: 'stable',
}
const LOAD_ERROR = '[data-testid="errors-load-error"]'
const TABLE = '[data-testid="errors"]'
let wrapper: VueWrapper

async function show() {
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
  wrapper = mount(ErrorMonitor, { global: { plugins: [i18n], stubs: { teleport: true } } })
  await flushPromises()
}
async function refresh() {
  await wrapper.findAll('button').find((b) => b.text() === T.refresh)!.trigger('click')
  await flushPromises()
}

describe('ErrorMonitor list (#14778)', () => {
  beforeEach(() => {
    api.getErrorStatistics.mockReset().mockResolvedValue(STATS)
    api.getRecentErrors.mockReset().mockResolvedValue({ errors: [ROW], total: 1 })
    api.getErrorCategories.mockReset().mockResolvedValue({ categories: [] })
    api.getErrorComponents.mockReset().mockResolvedValue({ components: [] })
  })
  afterEach(() => { wrapper.unmount() })

  it('shows an error in the table, and its message opens the details', async () => {
    await show()
    const cells = wrapper.find(TABLE).findAll('tbody td').map((td) => td.text())
    expect(cells.slice(0, 5)).toEqual([T.active, 'critical', 'disk almost full', 'node-a', 'service'])
    expect(wrapper.text()).not.toContain(T.errorDetails)
    await wrapper.find(TABLE).find('tbody button').trigger('click')
    expect(wrapper.text()).toContain(T.errorDetails)
  })

  it('says that there are no errors after an answer without any', async () => {
    api.getRecentErrors.mockResolvedValue({ errors: [], total: 0 })
    await show()
    expect(wrapper.find(TABLE).text()).toContain(T.noErrorsFound)
    expect(wrapper.find(LOAD_ERROR).exists()).toBe(false)
  })

  it('says that it is loading, not that there are no errors, until the first answer', async () => {
    api.getRecentErrors.mockReturnValue(new Promise(() => {}))
    await show()
    expect(wrapper.find(TABLE).text()).toContain(T.loading)
    for (const text of [T.noErrorsFound, T.noUnresolvedErrors, T.noCategories, T.noComponents, T.totalErrors]) {
      expect(wrapper.text()).not.toContain(text)
    }
  })

  it('shows neither "no errors" nor zeros when nothing has loaded', async () => {
    api.getRecentErrors.mockRejectedValue(new Error('HTTP 503'))
    await show()
    expect(wrapper.find(LOAD_ERROR).text()).toContain(T.loadFailed)
    expect(wrapper.text()).not.toContain(T.noErrorsFound)
    expect(wrapper.text()).not.toContain(T.noUnresolvedErrors)
    expect(wrapper.text()).not.toContain(T.totalErrors)
  })

  it('keeps the last list after a failed refresh, and says that it may be old', async () => {
    await show()
    api.getRecentErrors.mockRejectedValueOnce(new Error('HTTP 503'))
    await refresh()
    expect(wrapper.find(LOAD_ERROR).text()).toContain(T.refreshFailed)
    expect(wrapper.find(TABLE).text()).toContain('disk almost full')

    await refresh()
    expect(wrapper.find(LOAD_ERROR).exists()).toBe(false)
  })

  it('keeps the newest list when an older request answers last', async () => {
    let answerOlder!: (value: unknown) => void
    api.getRecentErrors.mockReturnValueOnce(new Promise((resolve) => { answerOlder = resolve }))
    await show()
    await wrapper.find('select').trigger('change')
    await flushPromises()
    answerOlder({ errors: [{ ...ROW, event_id: 'e0', message: 'older answer' }], total: 1 })
    await flushPromises()
    expect(wrapper.find(TABLE).text()).toContain('disk almost full')
    expect(wrapper.find(TABLE).text()).not.toContain('older answer')
  })

  it('ignores a request that fails after a newer one succeeded', async () => {
    let failOlder!: (err: Error) => void
    api.getRecentErrors.mockReturnValueOnce(new Promise((_, reject) => { failOlder = reject }))
    await show()
    await wrapper.find('select').trigger('change')
    await flushPromises()
    expect(api.getRecentErrors).toHaveBeenCalledTimes(2)
    failOlder(new Error('HTTP 503'))
    await flushPromises()
    expect(wrapper.find(LOAD_ERROR).exists()).toBe(false)
    expect(wrapper.find(TABLE).text()).toContain('disk almost full')
  })
})
