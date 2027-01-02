// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The analysis history routes are admin-only, so the scores panel mounts the history panel for admins only
 * and a non-admin never triggers its history and trends requests (#18748).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const user = vi.hoisted(() => ({ isAdmin: false }))

vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => user }))

import CodebaseIntelligenceScoresPanel from '../CodebaseIntelligenceScoresPanel.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const HistoryStub = { name: 'CodebaseAnalysisHistoryPanel', template: '<div data-testid="history-panel" />' }

const props = {
  securityScore: null, securityLoading: false, securityError: '', securityFindings: null,
  securityFindingsLoading: false, performanceScore: null, performanceLoading: false, performanceError: '',
  performanceFindings: null, performanceFindingsLoading: false, redisHealth: null, redisLoading: false,
  redisError: '', redisOptimizations: null, redisOptimizationsLoading: false, healthScore: null,
  qualityScore: null, suggestions: [],
}

function mountPanel() {
  return mount(CodebaseIntelligenceScoresPanel, {
    props,
    global: {
      plugins: [i18n],
      stubs: { Icon: true, HealthScoreGauge: true, CodebaseAnalysisHistoryPanel: HistoryStub },
    },
  })
}

describe('CodebaseIntelligenceScoresPanel admin gate (#18748)', () => {
  beforeEach(() => { user.isAdmin = false })

  it('does not mount the history panel for a non-admin', () => {
    expect(mountPanel().find('[data-testid="history-panel"]').exists()).toBe(false)
  })

  it('mounts the history panel for an admin', () => {
    user.isAdmin = true
    expect(mountPanel().find('[data-testid="history-panel"]').exists()).toBe(true)
  })
})

describe('CodebaseIntelligenceScoresPanel security retry (#24631)', () => {
  it.each([[true, 'scan-security'], [false, 'refresh-security']])(
    'repeats what failed (securityScanFailed=%s)', async (securityScanFailed, event) => {
      const w = mountPanel()
      await w.setProps({ securityError: 'boom', securityScanFailed })
      await w.get('.security-card [data-testid="section-retry"]').trigger('click')
      expect(w.emitted(event)).toHaveLength(1)
      expect(w.emitted(event === 'scan-security' ? 'refresh-security' : 'scan-security')).toBeUndefined()
    })
})
