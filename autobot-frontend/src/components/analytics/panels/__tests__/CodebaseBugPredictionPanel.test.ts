// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The bug prediction panel says when a run did not cover every matching file (#24591).
 */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

import CodebaseBugPredictionPanel from '../CodebaseBugPredictionPanel.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

function panel(partial: boolean) {
  return mount(CodebaseBugPredictionPanel, {
    global: { plugins: [i18n] },
    props: {
      analysis: {
        timestamp: '2026-12-01T10:00:00Z',
        total_files: partial ? 5 : 1,
        analyzed_files: 1,
        partial,
        high_risk_count: 0,
        files: [{ file_path: 'a.py', risk_score: 10, risk_level: 'minimal', factors: {} }],
      },
      loading: false,
      error: null,
      wasInterrupted: false,
    },
  })
}

describe('CodebaseBugPredictionPanel coverage notice', () => {
  it('says how many of the matching files were analyzed', () => {
    expect(panel(true).get('.partial-coverage').text()).toContain('Only 1 of 5 matching files were analyzed.')
  })

  it('says nothing when every file was covered', () => {
    expect(panel(false).find('.partial-coverage').exists()).toBe(false)
  })
})

describe('CodebaseBugPredictionPanel retry (#24631)', () => {
  it.each([[true, 'scan'], [false, 'refresh']])('repeats what failed (scanFailed=%s)', async (scanFailed, event) => {
    const w = mount(CodebaseBugPredictionPanel, {
      global: { plugins: [i18n] },
      props: { analysis: null, loading: false, error: 'boom', wasInterrupted: false, scanFailed },
    })
    await w.get('[data-testid="section-retry"]').trigger('click')
    expect(Object.keys(w.emitted())).toContain(event)
    expect(w.emitted(event === 'scan' ? 'refresh' : 'scan')).toBeUndefined()
  })
})
