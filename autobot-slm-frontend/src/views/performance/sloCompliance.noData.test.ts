// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #22160 — without traces the Performance pages say "No data": for the SLO compliance, never 0% and
 * never a missed target, and for latency and error rate, never a good 0. A measured figure is shown.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { ref } from 'vue'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import PerformanceView from '../PerformanceView.vue'
import PerformanceOverview from './PerformanceOverview.vue'
import SLODashboard from './SLODashboard.vue'

const state = vi.hoisted(() => ({ compliance: null as number | null, traces: 0 }))

vi.mock('@/composables/usePerformanceMonitoring', () => ({
  usePerformanceMonitoring: () => ({
    overview: ref({
      avg_latency_ms: 0, p95_latency_ms: 0, p99_latency_ms: 0, throughput_rpm: 0, error_rate_percent: 0,
      total_traces: state.traces, active_slos: 1, slo_compliance_percent: state.compliance, top_slow_traces: [],
    }),
    slos: ref([{
      slo_id: 's-1', name: 'Fast', description: null, target_percent: 99, metric_type: 'latency', threshold_value: 1,
      threshold_unit: 'ms', window_days: 30, node_id: null, enabled: true, current_compliance: state.compliance,
    }]),
    loading: ref(false),
    error: ref(null),
    poller: { start: () => undefined },
    startPolling: () => undefined,
    fetchSLOs: () => undefined,
  }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const NO_DATA = en.performanceView.noData
const Layout = { template: '<div><slot name="header-end" /></div>' }

function textOf(page: object): string {
  return mount(page, {
    global: { plugins: [i18n], stubs: { TabbedRouteLayout: Layout, PollingPausedAlert: true } },
  }).text()
}

const PAGES: [string, object][] = [
  ['PerformanceView', PerformanceView],
  ['PerformanceOverview', PerformanceOverview],
  ['SLODashboard', SLODashboard],
]

describe('SLO compliance without traces (#22160)', () => {
  beforeEach(() => {
    state.compliance = null
    state.traces = 0
  })

  it.each(PAGES)('%s says that there is no data', (_name, page) => {
    const text = textOf(page)
    expect(text).toContain(NO_DATA)
    expect(text).not.toMatch(/(?<![\d.])0(\.0+)?(ms|s|%)/)
    expect(text).not.toContain('Breached')
  })

  it.each(PAGES)('%s shows a measured figure, also a measured 0', (_name, page) => {
    state.compliance = 0
    state.traces = 3
    const text = textOf(page)
    expect(text).toContain('0.0%')
    expect(text).not.toContain(NO_DATA)
  })
})
