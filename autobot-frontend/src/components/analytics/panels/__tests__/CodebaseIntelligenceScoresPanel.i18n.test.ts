// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The score cards render their counts through locale keys, with the singular and plural forms (#23164).
 */
import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ isAdmin: false }) }))

import CodebaseIntelligenceScoresPanel from '../CodebaseIntelligenceScoresPanel.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

const props = {
  securityScore: {
    security_score: 70, grade: 'B', status_message: '', critical_issues: 2, high_issues: 3, files_analyzed: 1,
  },
  performanceScore: { performance_score: 80, grade: 'A', status_message: '', total_issues: 1, files_analyzed: 5 },
  redisHealth: { health_score: 90, grade: 'A', status_message: '', total_issues: 4, total_files: 6 },
  healthScore: {
    health_score: 60, total_files: 7, technical_debt_hours: 8, issues_count: { critical: 9, high: 10 },
  },
  securityLoading: false, securityError: '', securityFindings: null, securityFindingsLoading: false,
  performanceLoading: false, performanceError: '', performanceFindings: null, performanceFindingsLoading: false,
  redisLoading: false, redisError: '', redisOptimizations: null, redisOptimizationsLoading: false,
  qualityScore: null, suggestions: [],
}

describe('CodebaseIntelligenceScoresPanel counts (#23164)', () => {
  it('renders each count through its key', () => {
    const wrapper = mount(CodebaseIntelligenceScoresPanel, {
      props: props as never,
      global: {
        plugins: [i18n],
        stubs: { Icon: true, HealthScoreGauge: true, CodebaseAnalysisHistoryPanel: true },
      },
    })
    const details = wrapper.findAll('.detail-item').map((item) => item.text())

    expect(details).toEqual([
      '2 critical', '3 high', '1 file',
      '1 issue', '5 files',
      '4 issues', '6 files',
      '9 critical', '10 high', '7 files', '8h debt',
    ])
  })
})
