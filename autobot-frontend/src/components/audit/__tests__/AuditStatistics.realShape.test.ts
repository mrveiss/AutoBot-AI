// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The statistics panel fed with what GET /audit/statistics sends: counts the server made over the whole log.
// It tells loading, failed, no entries and figures apart (#21513).

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import AuditStatistics from '../AuditStatistics.vue'
import type { AuditStatistics as Figures } from '@/types/audit'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', missingWarn: false, messages: { en } })
const L = en.audit.statistics

const served: Figures = {
  total_logged: 42,
  total_failed: 1,
  redis_available: true,
  entries_last_24h: 7,
  total_entries: 900,
  success_count: 600,
  denied_count: 100,
  failed_count: 80,
  error_count: 20,
  attempted_count: 90,
  other_count: 10,
  success_rate: 74.1,
  top_operations: [{ operation: 'file.delete', count: 300 }],
  top_users: [{ user_id: 'u-1', user_name: 'Alice', count: 500 }],
}
const empty: Figures = {
  ...served,
  total_entries: 0,
  success_count: 0,
  denied_count: 0,
  failed_count: 0,
  error_count: 0,
  attempted_count: 0,
  other_count: 0,
  success_rate: undefined,
  top_operations: [],
  top_users: [],
}

function render(statistics: Figures | null, extra: { loading?: boolean; failed?: boolean } = {}) {
  return mount(AuditStatistics, {
    props: { statistics, vmInfo: { vm_source: 'host', vm_name: 'vm-a' }, ...extra },
    global: { plugins: [i18n], stubs: { Icon: true } },
  })
}
const valueOf = (w: ReturnType<typeof render>, label: string) =>
  w.findAll('.stat-card').find((c) => c.find('.stat-label').text() === label)!.find('.stat-value').text()

describe('AuditStatistics with a real-shaped server response', () => {
  it('shows the counts and rate the server sent', () => {
    const w = render(served)

    expect(valueOf(w, L.totalEvents)).toBe('900')
    expect(valueOf(w, L.successful)).toBe('600')
    expect(valueOf(w, L.denied)).toBe('100')
    expect(valueOf(w, L.failed)).toBe('80')
    expect(valueOf(w, L.error)).toBe('20')
    expect(valueOf(w, L.attempted)).toBe('90')
    expect(valueOf(w, L.other)).toBe('10')
    expect(valueOf(w, L.successRate)).toBe('74%')
    expect(w.text()).toContain(L.rateBasis)
    expect(w.text()).toContain('Alice')
    expect(w.text()).toContain('File.Delete')
  })

  it('shows no rate, not 0%, when nothing has finished', () => {
    const w = render({ ...empty, total_entries: 2, attempted_count: 2 })

    expect(valueOf(w, L.successRate)).toBe(L.noRate)
    expect(w.text()).not.toContain('%')
  })

  it('says there are no entries instead of showing zero cards', () => {
    const w = render(empty)

    expect(w.text()).toContain(L.noEntries)
    expect(w.findAll('.stat-card')).toHaveLength(0)
  })

  it('says a failed read failed, with no figures', () => {
    const w = render(null, { failed: true })

    expect(w.find('[role="alert"]').text()).toBe(L.loadFailed)
    expect(w.findAll('.stat-card')).toHaveLength(0)
  })

  it('says it is loading before the first answer', () => {
    const w = render(null, { loading: true })

    expect(w.text()).toBe(L.loading)
  })
})
