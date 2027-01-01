// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// AuditLogTable pages through the kit BasePagination (#14780) and keeps its cursor contract:
// Next follows hasMore, and the parent still receives prev-page / next-page.

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import AuditLogTable from '../AuditLogTable.vue'
import AuditTimeline from '../AuditTimeline.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', missingWarn: false, messages: { en } })
const L = en.audit.logTable

function render(props: Record<string, unknown>) {
  return mount(AuditLogTable, { props: { entries: [], ...props }, global: { plugins: [i18n], stubs: { BaseModal: true, Icon: true } } })
}
const button = (w: ReturnType<typeof render>, text: string) => w.findAll('nav button').find((b) => b.text() === text)!

describe('AuditLogTable pagination', () => {
  it('is a named nav with the page summary', () => {
    const w = render({ currentPage: 3, hasMore: true })
    expect(w.find('nav').attributes('aria-label')).toBe(L.paginationAria)
    expect(w.find('nav').text()).toContain(L.pageOf.replace('{page}', '3'))
  })

  // Each direction on its own: clicking both and counting one emit of each would also pass with
  // the prev/next mapping inverted (#19078 review).
  it('Next emits next-page and never prev-page', async () => {
    const w = render({ currentPage: 2, hasMore: true })
    await button(w, L.next).trigger('click')
    expect(w.emitted('next-page')).toHaveLength(1)
    expect(w.emitted('prev-page')).toBeUndefined()
  })

  it('Previous emits prev-page and never next-page', async () => {
    const w = render({ currentPage: 2, hasMore: true })
    await button(w, L.previous).trigger('click')
    expect(w.emitted('prev-page')).toHaveLength(1)
    expect(w.emitted('next-page')).toBeUndefined()
  })

  it('disables Next when there is no further page, and Previous on page 1', () => {
    const w = render({ currentPage: 1, hasMore: false })
    expect(button(w, L.next).attributes('disabled')).toBeDefined()
    expect(button(w, L.previous).attributes('disabled')).toBeDefined()
  })
})

// The API sends the canonical event outcome, an open string (auth.mfa has `verified`): an
// outcome the badge map does not know renders its own text and the fallback icon (#20173).
describe('AuditLogTable with an off-vocabulary result', () => {
  const entry = {
    id: 'e1', timestamp: 1_700_000_000, date: '2023-11-14', operation: 'auth.mfa', result: 'verified',
    user_id: 'alice', ip_address: null, session_id: null, user_role: null, resource: null,
    vm_source: null, vm_name: null, details: {}, performance_ms: null
  }

  it('renders the real outcome text with the fallback icon and does not throw', () => {
    const w = render({ entries: [entry], currentPage: 1, hasMore: false })
    const badge = w.find('.result-badge')
    expect(badge.text()).toContain('verified')
    expect(badge.find('icon-stub').attributes('name')).toBe('question-circle')
  })
})

describe('result styling follows the server grouping (#21513)', () => {
  const entry = {
    id: 'e2', timestamp: 1_700_000_000, date: '2023-11-14', operation: 'secret.access', result: 'failure',
    result_group: 'failed', user_id: 'alice', details: {}
  }

  it('styles a `failure` row as failed and still reads `failure`', () => {
    const w = render({ entries: [entry], currentPage: 1, hasMore: false })
    const badge = w.find('.result-badge')

    expect(badge.classes()).toContain('badge-failed')
    expect(w.find('.entry-row').classes()).toContain('result-failed')
    expect(badge.text()).toContain('failure')
    expect(badge.find('icon-stub').attributes('name')).toBe('times-circle')
  })

  it('does the same in the timeline', () => {
    const w = mount(AuditTimeline, {
      props: { type: 'user', entityId: 'alice', entries: [entry], loading: false },
      global: { plugins: [i18n], stubs: { Icon: true } }
    })

    expect(w.find('.result-badge').classes()).toContain('badge-failed')
    expect(w.find('.result-badge').text()).toBe('failure')
  })
})
