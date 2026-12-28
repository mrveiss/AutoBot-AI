// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * With no source selected the empty charts panel's Index button starts no run (#23166).
 */
import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import CodebaseChartsSection from '../panels/CodebaseChartsSection.vue'

vi.mock('@/components/charts', () => ({
  ProblemTypesChart: {}, SeverityBarChart: {}, RaceConditionsDonut: {}, TopFilesChart: {},
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

describe('CodebaseChartsSection with no source (#23166)', () => {
  it('disables the Index button and says why', () => {
    const wrapper = mount(CodebaseChartsSection, {
      props: {
        codebaseStats: null,
        chartData: null,
        chartDataLoading: false,
        chartDataError: '',
        unifiedReportLoading: false,
        unifiedReportError: '',
        selectedCategory: 'all',
        availableCategories: [],
        analyzing: false,
        hasSource: false,
      },
      global: { plugins: [i18n] },
    })
    const index = wrapper.findAll('button').find((b) => b.text().includes(en.analytics.codebase.buttons.indexCodebase))

    expect(index?.attributes('disabled')).toBeDefined()
    expect(index?.attributes('title')).toBe(en.analytics.codebase.impact.needsSource)
  })
})
