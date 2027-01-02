// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** A scan that failed or was lost is said above the earlier results, which stay (#22612). */
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import CodebaseCrossLanguagePanel from '../CodebaseCrossLanguagePanel.vue'
import en from '@/i18n/locales/en.json'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const analysis = {
  python_files_analyzed: 1,
  typescript_files_analyzed: 1,
  vue_files_analyzed: 0,
  total_patterns: 0,
  critical_issues: 0,
  high_issues: 0,
  analysis_time_ms: 1,
  dto_mismatches: [],
  validation_duplications: [],
  api_contract_mismatches: [],
  pattern_matches: [],
}

const panel = (props: { loading: boolean; error: string; analysis: typeof analysis | null }) =>
  mount(CodebaseCrossLanguagePanel, {
    props: props as never,
    global: { plugins: [i18n], stubs: { Icon: true, EmptyState: true } },
  })

describe('CodebaseCrossLanguagePanel with a failed scan (#22612)', () => {
  it('shows the error and the earlier results', () => {
    const wrapper = panel({ loading: false, error: 'scan failed', analysis })
    expect(wrapper.find('[data-testid="section-failed"]').text()).toContain('scan failed')
    expect(wrapper.find('.summary-cards').exists()).toBe(true)
  })

  it('says which list could not be read and what the comparison left out', async () => {
    const wrapper = panel({
      loading: false,
      error: '',
      analysis: { ...analysis, incomplete: ['ChromaDB unavailable: RuntimeError'], unread_sections: ['dto_mismatches'] },
    } as never)
    expect(wrapper.find('.incomplete-note').text()).toContain('ChromaDB unavailable: RuntimeError')
    expect(wrapper.find('.unread-section').text()).toContain('DTO/Type Mismatches')
    await wrapper.find('.unread-section button').trigger('click')
    expect(wrapper.emitted('read-again')).toHaveLength(1)
    expect(wrapper.emitted('refresh')).toBeUndefined()
    expect(wrapper.find('.summary-card.info .summary-value').text()).toBe('—')
    const complete = panel({ loading: false, error: '', analysis })
    expect(complete.find('.incomplete-note').exists()).toBe(false)
    expect(complete.find('.unread-section').exists()).toBe(false)
  })

  it('only reads again on Refresh; Retry alone asks for a retry', async () => {
    const wrapper = panel({ loading: false, error: 'scan failed', analysis })
    await wrapper.find('.section-refresh-btn').trigger('click')
    expect(wrapper.emitted('read-again')).toHaveLength(1)
    expect(wrapper.emitted('refresh')).toBeUndefined()
    await wrapper.find('[data-testid="section-retry"]').trigger('click')
    expect(wrapper.emitted('refresh')).toHaveLength(1)
  })

  it('keeps the earlier results while a scan runs', () => {
    const wrapper = panel({ loading: true, error: '', analysis })
    expect(wrapper.find('.summary-cards').exists()).toBe(true)
    expect(wrapper.find('[data-testid="section-loading"]').exists()).toBe(false)
  })

  it('does not call a failed first scan "no data"', () => {
    const wrapper = panel({ loading: false, error: 'scan failed', analysis: null })
    expect(wrapper.find('[data-testid="section-failed"]').exists()).toBe(true)
    expect(wrapper.html()).not.toContain(en.analytics.codebase.crossLanguage.noData)
  })
})
