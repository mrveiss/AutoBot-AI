// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The progress line says what it counts and styles itself from a state enum (#23115).
 */
import { describe, it, expect } from 'vitest'
import { ref } from 'vue'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import type { AnalyticsProgressState } from '@/composables/analytics/useAnalyticsProgressState'
import AnalyticsProgressSection from '../AnalyticsProgressSection.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const status = en.analytics.codebase.status
const progress = en.analytics.codebase.progress
const scanRunner = {
  running: ref(false), results: ref([]), completedCount: ref(0), totalCount: ref(0), progress: ref(0),
}

const render = (progressStatus: string, progressState?: AnalyticsProgressState) =>
  mount(AnalyticsProgressSection, {
    props: {
      analyzing: false, analyzingCodeSmells: false, progressStatus, progressState, progressPercent: 0,
      currentJobId: null, jobPhases: null, jobBatches: null, jobStats: null,
      scanRunner: scanRunner as never, codeSmellsProgressTitle: '',
    },
    global: { plugins: [i18n], stubs: { RunStateNotice: true, Icon: true } },
  })

describe('AnalyticsProgressSection progress state (#23115)', () => {
  it('panel loads are labelled as panels, not as indexing, and never "completed successfully"', () => {
    const wrapper = render(status.panelsLoaded.replace('{loaded}', '12').replace('{total}', '12'), 'panelsLoaded')
    expect(wrapper.text()).toContain(progress.panelsStatus)
    expect(wrapper.text()).not.toContain(progress.indexingStatus)
    expect(wrapper.text()).toContain('12 / 12')
    expect(wrapper.text()).not.toContain('completed successfully')
  })

  it('a failed load shows the failure style whatever the text says (killed-run case)', () => {
    const wrapper = render('Analysis finished', 'panelsFailed')
    expect(wrapper.find('.progress-title icon-stub').attributes('name')).toBe('times-circle')
  })

  it('the style follows the state, not substrings of the translated text', () => {
    expect(render('x completed y', 'idle').find('.progress-title icon-stub').attributes('name')).toBe('info-circle')
    expect(render('x failed y', 'panelsLoaded').find('.progress-title icon-stub').attributes('name')).toBe('check-circle')
  })

  const iconOf = (state: AnalyticsProgressState, text = 'any text') =>
    render(text, state).find('.progress-title icon-stub').attributes('name')

  it.each([
    ['indexingCompleted', 'check-circle'],
    ['indexingFailed', 'times-circle'],
    ['indexingCancelled', 'times-circle'],
    ['scansCompleted', 'check-circle'],
    ['scansPartial', 'times-circle'],
    ['exportFailed', 'times-circle'],
  ] as const)('the %s state shows %s', (state, icon) => {
    expect(iconOf(state)).toBe(icon)
  })

  it('an indexing outcome keeps the indexing heading, not the panels heading', () => {
    expect(render('x', 'indexingCompleted').text()).toContain(progress.indexingStatus)
  })

  it('changing the English text does not change an indexing outcome icon', () => {
    expect(iconOf('indexingCompleted', 'Done and dusted')).toBe('check-circle')
    expect(iconOf('indexingFailed', 'Indexing completed!')).toBe('times-circle')
    expect(iconOf('idle', 'Indexing completed!')).toBe('info-circle')
  })
})
