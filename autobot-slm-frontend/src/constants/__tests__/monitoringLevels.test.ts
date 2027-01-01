// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * One figure gets one colour on every monitoring screen (#22161): the real components are mounted
 * with values on both sides of each limit.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { ref } from 'vue'
import { createI18n } from 'vue-i18n'
import { BaseProgress, BaseSwitch } from '@autobot/ui'
import en from '@/locales/en.json'
import { useAutobotApi } from '@/composables/useAutobotApi'
import NodeCard from '@/components/fleet/NodeCard.vue'
import NPUUsageBar from '@/components/fleet/NPUUsageBar.vue'
import NPUDetailsPanel from '@/components/fleet/NPUDetailsPanel.vue'
import NPUPerformanceMetrics from '@/components/fleet/NPUPerformanceMetrics.vue'
import LoadBalancingView from '@/components/fleet/LoadBalancingView.vue'
import PerformanceView from '@/views/PerformanceView.vue'
import PerformanceOverview from '@/views/performance/PerformanceOverview.vue'
import SLODashboard from '@/views/performance/SLODashboard.vue'
import MetricsDetailsView from '@/views/monitoring/MetricsDetailsView.vue'

const state = vi.hoisted(() => ({
  latency: 0,
  errorRate: 0,
  compliance: 0,
  nodes: [] as Record<string, unknown>[],
  npu: null as unknown,
}))

vi.mock('@/stores/fleet', () => ({
  useFleetStore: () => ({
    getNodeUpdateSummary: () => null,
    npuFleetMetrics: { total_nodes: state.nodes.length, online_nodes: state.nodes.length, node_metrics: state.nodes },
    npuNodes: [],
    npuLoadBalancingConfig: null,
    npuWorkerConfigs: new Map(),
    getNode: () => undefined,
    fetchNpuNodes: () => Promise.resolve(),
    fetchNpuFleetMetrics: () => Promise.resolve(),
    fetchNpuLoadBalancing: () => Promise.resolve(),
    fetchNpuWorkerConfig: () => Promise.resolve(null),
    fetchNpuNodeMetrics: () => Promise.resolve(state.npu),
  }),
}))

vi.mock('@/composables/usePerformanceMonitoring', () => ({
  usePerformanceMonitoring: () => ({
    overview: ref({
      avg_latency_ms: state.latency, p95_latency_ms: state.latency, p99_latency_ms: state.latency,
      throughput_rpm: 1, error_rate_percent: state.errorRate, total_traces: 1, active_slos: 1,
      slo_compliance_percent: state.compliance, top_slow_traces: [],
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

vi.mock('@/composables/useFleetMetrics', () => ({
  useFleetMetrics: () => ({
    fleetMetrics: ref(null),
    performanceOverview: ref({
      avg_response_time_ms: 1, p95_response_time_ms: 1, request_rate: 1, error_rate: state.errorRate,
    }),
    npuFleetMetrics: ref(null),
    prometheusExport: ref(null),
    isLoading: ref(false),
    error: ref(null),
    lastUpdate: ref(null),
    refreshMetrics: () => Promise.resolve(true),
    fetchPrometheusExport: () => Promise.resolve(),
  }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const Layout = { template: '<div><slot name="header-end" /></div>' }
const global = { plugins: [i18n], stubs: { TabbedRouteLayout: Layout, PollingPausedAlert: true, teleport: true } }

let wrapper: VueWrapper
const show = (component: object, props: Record<string, unknown> = {}) => {
  wrapper = mount(component, { props, global }) as VueWrapper
  return wrapper
}
/** The classes of the element whose own text is exactly `text`. */
const classesOf = (text: string) =>
  wrapper.findAll('span, div, p').filter((el) => el.element.children.length === 0 && el.text() === text)
    .map((el) => el.classes().join(' '))

afterEach(() => wrapper?.unmount())

const node = (percent: number) => ({
  node_id: 'n', hostname: 'h', ip_address: 'n/a', status: 'online', roles: [],
  health: { cpu_percent: percent, memory_percent: percent, disk_percent: percent },
})

// The value just below each line and the value on it.
const USAGE: [number, string, string][] = [
  [69, 'bg-autobot-dot-ok', 'success'],
  [70, 'bg-autobot-dot-warn', 'warning'],
  [89, 'bg-autobot-dot-warn', 'warning'],
  [90, 'bg-autobot-dot-bad', 'error'],
]

describe('usage percentages', () => {
  it.each(USAGE)('%d%% on the node card and on an NPU bar', (percent, dot, variant) => {
    show(NodeCard, { node: node(percent) })
    const bars = wrapper.findAll('[role="progressbar"] > div')
    expect(bars).toHaveLength(3)
    for (const bar of bars) expect(bar.classes()).toContain(dot)
    wrapper.unmount()
    show(NPUUsageBar, { label: 'u', text: 'u', percent })
    expect(wrapper.findComponent(BaseProgress).props('variant')).toBe(variant)
  })

  it.each([
    [69, 'text-autobot-success'],
    [70, 'text-autobot-pill-warn-fg'],
    [90, 'text-autobot-error'],
  ])('%d%% utilisation in the NPU performance list', async (utilization, colour) => {
    state.nodes = [{ node_id: 'w', online: true, utilization }]
    show(NPUPerformanceMetrics)
    await flushPromises()
    expect(classesOf(`${utilization.toFixed(1)}%`).join(' ')).toContain(colour)
  })
})

describe('the metric summary of the admin tab', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('grades a usage figure by the same lines', async () => {
    const components = { cpu_usage: '69%', memory_usage: '89%', disk_usage: '90%' }
    vi.stubGlobal('fetch', vi.fn(async () =>
      new Response(JSON.stringify({ components }), { status: 200, headers: { 'content-type': 'application/json' } })))
    const { metrics } = await useAutobotApi().getMetricsSummary()
    expect(metrics.map((metric) => metric.status)).toEqual(['good', 'warning', 'critical'])
  })
})

describe('temperature, the same on the NPU list and the NPU panel', () => {
  it.each([
    [59, 'text-autobot-success'],
    [60, 'text-autobot-pill-warn-fg'],
    [74, 'text-autobot-pill-warn-fg'],
    [75, 'text-autobot-error'],
  ])('%d degrees', async (temperature, colour) => {
    const figures = { node_id: 'w', online: true, temperature_celsius: temperature }
    state.nodes = [figures]
    state.npu = figures
    const shown = `${temperature.toFixed(1)}°C`
    show(NPUPerformanceMetrics)
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text().startsWith('w'))!.trigger('click')
    expect(classesOf(shown).join(' ')).toContain(colour)
    wrapper.unmount()
    show(NPUDetailsPanel, { node: node(0), npuStatus: null })
    await flushPromises()
    expect(classesOf(shown).join(' ')).toContain(colour)
  })
})

describe('error rate, the same on the three screens that colour it', () => {
  it.each([
    [0.99, 'text-autobot-success'],
    [1, 'text-autobot-warning'],
    [4.99, 'text-autobot-warning'],
    [5, 'text-autobot-error'],
  ])('%d%%', async (rate, colour) => {
    state.errorRate = rate
    for (const page of [PerformanceView, PerformanceOverview, MetricsDetailsView]) {
      show(page)
      await flushPromises()
      expect(classesOf(`${rate.toFixed(2)}%`).join(' ')).toContain(colour)
      wrapper.unmount()
    }
  })
})

describe('latency, the same in the performance header and on its card', () => {
  it.each([
    [199, 'text-autobot-success'],
    [200, 'text-autobot-warning'],
    [999, 'text-autobot-warning'],
    [1000, 'text-autobot-error'],
  ])('%d ms', (latency, colour) => {
    state.latency = latency
    show(PerformanceView)
    expect(classesOf(`${latency.toFixed(1)}ms`).join(' ')).toContain(colour)
    wrapper.unmount()
    show(PerformanceOverview)
    // The average and P95 cards come first.
    for (const card of wrapper.findAll('p.text-3xl').slice(0, 2)) expect(card.classes()).toContain(colour)
  })
})

describe('mean SLO compliance, the same in the header and on the overview bar', () => {
  it.each([
    [94.9, 'text-autobot-error', 'bg-autobot-dot-bad'],
    [95, 'text-autobot-warning', 'bg-autobot-dot-warn'],
    [99, 'text-autobot-success', 'bg-autobot-dot-ok'],
  ])('%d%%', (compliance, text, dot) => {
    state.compliance = compliance
    show(PerformanceView)
    expect(classesOf(`${compliance.toFixed(1)}%`).join(' ')).toContain(text)
    wrapper.unmount()
    show(PerformanceOverview)
    expect(wrapper.find(`div.${dot}`).exists()).toBe(true)
  })
})

describe('one SLO against its own target of 99%', () => {
  it.each([
    [99, 'Met', 'bg-autobot-dot-ok'],
    [98, 'At Risk', 'bg-autobot-dot-warn'],
    [97.9, 'Breached', 'bg-autobot-dot-bad'],
  ])('%d%%', (compliance, word, dot) => {
    state.compliance = compliance
    show(SLODashboard)
    expect(wrapper.text()).toContain(word)
    expect(wrapper.find(`div.${dot}`).exists()).toBe(true)
  })
})

describe('the utilisation spread between NPU workers', () => {
  it.each([
    [20, 'loadWellDistributed'],
    [21, 'moderateUtilizationSpread'],
    [40, 'moderateUtilizationSpread'],
    [41, 'highUtilizationSpread'],
  ] as const)('%d points', async (spread, key) => {
    state.nodes = [{ node_id: 'a', utilization: 0 }, { node_id: 'b', utilization: spread }]
    show(LoadBalancingView)
    wrapper.findComponent(BaseSwitch).vm.$emit('update:modelValue', true)
    await flushPromises()
    const advice = en.fleet.loadBalancingView[key].replace('{spread}', String(spread))
    expect(wrapper.text()).toContain(advice)
  })
})
