// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// The text filters emit once typing pauses: every emit reloads the list and the figures (#21513).

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import AuditFilters from '../AuditFilters.vue'
import { DEFAULT_AUDIT_FILTER } from '@/types/audit'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const render = () =>
  mount(AuditFilters, {
    props: { filter: { ...DEFAULT_AUDIT_FILTER }, operationCategories: {} },
    global: { plugins: [i18n], stubs: { Icon: true } },
  })

describe('AuditFilters text fields', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('emits once for a run of key presses, and keeps the text of each field', async () => {
    const w = render()
    for (const text of ['a', 'al', 'ali']) await w.find('#user-id').setValue(text)
    await w.find('#vm-name').setValue('redis')
    expect(w.emitted('update:filter')).toBeUndefined()

    vi.advanceTimersByTime(300)
    expect(w.emitted('update:filter')).toEqual([[{ userId: 'ali' }], [{ vmName: 'redis' }]])
  })

  it('keeps the unsent text of one field when another field reloads the filters', async () => {
    const w = render()
    await w.find('#user-id').setValue('ali')
    vi.advanceTimersByTime(200)
    await w.find('#vm-name').setValue('redis')
    vi.advanceTimersByTime(100)
    // the parent applies the first field, as the view does
    await w.setProps({ filter: { ...DEFAULT_AUDIT_FILTER, userId: 'ali' } })

    expect((w.find('#vm-name').element as HTMLInputElement).value).toBe('redis')
    expect((w.find('#user-id').element as HTMLInputElement).value).toBe('ali')
    vi.advanceTimersByTime(200)
    expect(w.emitted('update:filter')).toEqual([[{ userId: 'ali' }], [{ vmName: 'redis' }]])
  })

  it('drops waiting text when the filters are reset', async () => {
    const w = render()
    await w.find('#session-id').setValue('s-1')
    await w.findAll('button').find((b) => b.text() === en.audit.filters.reset)!.trigger('click')
    vi.advanceTimersByTime(300)

    expect(w.emitted('reset')).toHaveLength(1)
    expect(w.emitted('update:filter')).toBeUndefined()
    expect((w.find('#session-id').element as HTMLInputElement).value).toBe('')
  })
})
