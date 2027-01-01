// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Page sizes, windows and fallback texts come from one place (#22161). The module is given other
 * values here, so a screen that still carries its own number asks for that one and fails.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import i18n from '@/i18n'
import LogViewer from '@/views/monitoring/LogViewer.vue'
import ErrorMonitor from '@/views/monitoring/ErrorMonitor.vue'
import TracingView from '@/views/performance/TracingView.vue'
import { useFleetMetrics } from '@/composables/useFleetMetrics'
import { usePerformanceMonitoring } from '@/composables/usePerformanceMonitoring'
import { useAutobotApi } from '@/composables/useAutobotApi'

vi.mock('@/constants/monitoring', async (original) => ({
  ...(await original<typeof import('@/constants/monitoring')>()),
  FLEET_LOG_PAGE_SIZE: 7,
  ERROR_PAGE_SIZE: 8,
  ERROR_BREAKDOWN_WINDOW_HOURS: 9,
  ERROR_CLEAR_AGE_DAYS: 2,
  TRACE_PAGE_SIZE: 11,
  TRACE_DEFAULT_WINDOW_HOURS: 6,
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: {}, query: {} }),
  useRouter: () => ({ push: vi.fn() }),
}))

let asked: URL[]
let wrapper: VueWrapper | undefined

const EMPTY_LISTS: Record<string, object> = {
  '/errors/statistics': {
    total_errors: 0, errors_24h: 0, errors_7d: 0, errors_30d: 0, resolved_count: 0, unresolved_count: 0,
    error_rate_per_hour: 0, trend: 'stable',
  },
  '/errors/recent': { errors: [], total: 0 },
  '/errors/categories': { categories: [] },
  '/errors/components': { components: [] },
}
const bodyOf = (path: string) => Object.entries(EMPTY_LISTS).find(([end]) => path.endsWith(end))?.[1] ?? {}

beforeEach(() => {
  asked = []
  setActivePinia(createPinia())
  vi.stubGlobal('fetch', vi.fn(async (input: unknown) => {
    const url = new URL(String(input), 'http://console.test')
    asked.push(url)
    return new Response(JSON.stringify(bodyOf(url.pathname)), { status: 200, headers: { 'content-type': 'application/json' } })
  }))
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  vi.unstubAllGlobals()
})

async function open(page: object): Promise<void> {
  wrapper = mount(page, { global: { plugins: [i18n] } }) as VueWrapper
  await flushPromises()
}

const query = (path: string, name: string) =>
  asked.find((url) => url.pathname.endsWith(path))?.searchParams.get(name)

describe('page sizes and windows', () => {
  it('the fleet log asks for the shared page size', async () => {
    await open(LogViewer)
    expect(query('/monitoring/logs', 'per_page')).toBe('7')
  })

  it('the error monitor asks for the shared page size and windows', async () => {
    const confirm = vi.fn(() => false)
    vi.stubGlobal('confirm', confirm)
    await open(ErrorMonitor)
    expect(query('/errors/recent', 'per_page')).toBe('8')
    expect(query('/errors/categories', 'hours')).toBe('9')
    expect(query('/errors/components', 'hours')).toBe('9')
    const clear = wrapper!.findAll('button').find((b) => b.text() === i18n.global.t('monitoring.errorMonitor.clearOld'))!
    await clear.trigger('click')
    expect(confirm).toHaveBeenCalledWith(i18n.global.t('monitoring.errorMonitor.confirmClearOld', { days: 2 }))
  })

  it('the trace list opens with the shared window and page size', async () => {
    await open(TracingView)
    expect(query('/performance/traces', 'hours')).toBe('6')
    expect(query('/performance/traces', 'per_page')).toBe('11')
  })
})

describe('the metric summary of the admin tab', () => {
  it('grades a usage figure by the same lines', async () => {
    const components = { cpu_usage: '69%', memory_usage: '89%', disk_usage: '90%' }
    vi.stubGlobal('fetch', vi.fn(async () =>
      new Response(JSON.stringify({ components }), { status: 200, headers: { 'content-type': 'application/json' } })))
    const { metrics } = await useAutobotApi().getMetricsSummary()
    expect(metrics.map((metric) => metric.status)).toEqual(['good', 'warning', 'critical'])
  })
})

describe('fallback texts', () => {
  beforeEach(() => {
    // A rejection that is not an Error has no message of its own.
    vi.stubGlobal('fetch', vi.fn(() => Promise.reject('down')))
    i18n.global.mergeLocaleMessage('en', {
      monitoring: { fetchErrors: { prometheus: 'fleet text from the locale' } },
      performance: { fetchErrors: { slos: 'slo text from the locale' } },
    })
  })

  it('a fleet metrics read that fails without a message shows the translated text', async () => {
    const metrics = useFleetMetrics({ autoFetch: false, pollInterval: 0 })
    await metrics.fetchPrometheusExport()
    expect(metrics.error.value).toBe('fleet text from the locale')
  })

  it('a performance read that fails without a message shows the translated text', async () => {
    const performance = usePerformanceMonitoring()
    await performance.fetchSLOs()
    expect(performance.error.value).toBe('slo text from the locale')
  })
})
