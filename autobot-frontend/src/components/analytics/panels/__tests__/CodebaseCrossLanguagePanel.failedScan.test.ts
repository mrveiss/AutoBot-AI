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
    expect(wrapper.find('.error-state').text()).toContain('scan failed')
    expect(wrapper.find('.summary-cards').exists()).toBe(true)
  })

  it('shows only the running state while a scan runs', () => {
    const wrapper = panel({ loading: true, error: '', analysis })
    expect(wrapper.find('.loading-state').exists()).toBe(true)
    expect(wrapper.find('.summary-cards').exists()).toBe(false)
  })

  it('does not call a failed first scan "no data"', () => {
    const wrapper = panel({ loading: false, error: 'scan failed', analysis: null })
    expect(wrapper.findComponent({ name: 'EmptyState' }).exists()).toBe(false)
  })
})
