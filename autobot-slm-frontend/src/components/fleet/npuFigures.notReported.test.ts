// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #24126: the NPU pages showed 0 for every figure a worker had not reported. A figure that is null reads
 * "Not reported" and has no bar, a measured 0 stays 0, and an average counts only what was reported.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import type { NPUFleetMetrics, NPUNodeStatus, NPUWorkerMetrics, SLMNode } from '@/types/slm'
import en from '@/locales/en.json'

const store = vi.hoisted(() => ({
  npuFleetMetrics: null as unknown,
  npuNodes: [] as unknown[],
  nonNpuNodes: [] as unknown[],
  nodeList: [] as unknown[],
  npuLoadBalancingConfig: null,
  npuWorkerConfigs: new Map(),
  statuses: new Map<string, unknown>(),
  getNpuStatus: (id: string): unknown => store.statuses.get(id),
  getNode: (): unknown => undefined,
  fetchNodes: vi.fn(),
  fetchNpuNodes: vi.fn(),
  fetchNpuLoadBalancing: vi.fn(),
  fetchNpuFleetMetrics: vi.fn(),
  fetchNpuNodeMetrics: vi.fn(),
  fetchNpuWorkerConfig: vi.fn(),
  fetchNpuStatus: vi.fn(),
  triggerNpuDetection: vi.fn(),
}))

vi.mock('@/stores/fleet', () => ({ useFleetStore: () => store }))

import LoadBalancingView from './LoadBalancingView.vue'
import NPUDetailsPanel from './NPUDetailsPanel.vue'
import NPUNodeCard from './NPUNodeCard.vue'
import NPUPerformanceMetrics from './NPUPerformanceMetrics.vue'
import NPUWorkerMonitor from './NPUWorkerMonitor.vue'

const NOT_REPORTED = en.fleet.notReported

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const global = { plugins: [i18n], stubs: { teleport: true } }

const node = (id: string) => ({ node_id: id, hostname: id, ip_address: 'n/a', status: 'online' }) as unknown as SLMNode

/** A worker that counted its requests, and measured nothing else. */
const sparse: NPUWorkerMetrics = {
  node_id: 'sparse',
  online: true,
  inference_count: 0,
  utilization: null,
  temperature_celsius: null,
  avg_latency_ms: null,
  throughput_rps: null,
  queue_depth: null,
  memory_used_gb: null,
  memory_total_gb: null,
  uptime_seconds: null,
  error_count: null,
  timestamp: null,
}
const full: NPUWorkerMetrics = { ...sparse, node_id: 'full', utilization: 50, queue_depth: 3, inference_count: 7 }

const fleet: NPUFleetMetrics = {
  total_nodes: 2,
  online_nodes: 2,
  total_inference_count: 7,
  avg_utilization: 50,
  avg_latency_ms: null,
  total_throughput_rps: null,
  total_queue_depth: 3,
  node_metrics: [full, sparse],
}

const status = (detected: Partial<NPUNodeStatus>): NPUNodeStatus => ({
  node_id: 'sparse',
  capabilities: null,
  loadedModels: [],
  queueDepth: null,
  lastHealthCheck: null,
  detectionStatus: 'detected',
  ...detected,
})

describe('NPU figures nobody reported (#24126)', () => {
  beforeEach(() => {
    store.npuFleetMetrics = fleet
    store.npuNodes = [node('full'), node('sparse')]
    store.statuses = new Map()
    store.fetchNpuFleetMetrics.mockResolvedValue(fleet)
    store.fetchNpuNodeMetrics.mockResolvedValue(sparse)
    store.fetchNpuWorkerConfig.mockResolvedValue(null)
    store.triggerNpuDetection.mockResolvedValue(true)
  })

  it('names them on the performance page, and keeps a measured 0', async () => {
    const wrapper = mount(NPUPerformanceMetrics, { global })
    await flushPromises()
    const [, sparseRow] = wrapper.findAll('button')
    await sparseRow.trigger('click')

    const text = wrapper.text()
    expect(text).toContain('Not reported')
    expect(text).not.toMatch(/\b0\.0/)
    expect(wrapper.findAll('[role="progressbar"]')).toHaveLength(0)
    const inferences = wrapper.findAll('.text-center').find((tile) => tile.text().includes('Inferences'))
    expect(inferences?.text()).toMatch(/^0/)
    wrapper.unmount()
  })

  it('averages only what was reported on the monitor page', async () => {
    const wrapper = mount(NPUWorkerMonitor, { global })
    await flushPromises()

    expect(wrapper.text()).toContain('Avg utilization: 50.0%')
    expect(wrapper.findAll('[role="progressbar"]').map((bar) => bar.attributes('aria-valuenow'))).toEqual(['50'])
    expect(wrapper.text()).toContain(NOT_REPORTED)
    wrapper.unmount()
  })

  it('shows on the load page which worker did not report its queue', async () => {
    const wrapper = mount(LoadBalancingView, { global })
    await flushPromises()

    expect(wrapper.text()).toContain('100%')
    expect(wrapper.text()).toContain(NOT_REPORTED)
    expect(wrapper.text()).not.toMatch(/\b0\.0%/)
    wrapper.unmount()
  })

  it('shows a detected worker without figures on its card', () => {
    const wrapper = mount(NPUNodeCard, {
      props: { node: node('sparse'), npuStatus: status({ capabilities: { deviceType: 'CPU', models: [] } }) },
      global,
    })

    expect(wrapper.text()).not.toContain(en.fleet.nPUNodeCard.detecting)
    expect(wrapper.text()).toContain('CPU')
    expect(wrapper.text()).toContain(NOT_REPORTED)
    expect(wrapper.text()).not.toContain('0%')
  })

  it.each([
    ['takes tasks', ['embedding_generation'], false],
    ['takes none', [], true],
    ['sends no list', null, false],
  ])('says beside the state of a worker that %s whether it takes none (#24465)', async (_case, taskTypes, said) => {
    const detected = status({ node_id: 'sparse', capabilities: { deviceType: 'CPU', models: [], taskTypes } })
    store.statuses = new Map([['sparse', detected]])
    store.npuNodes = [node('sparse')]
    const views = [
      mount(NPUNodeCard, { props: { node: node('sparse'), npuStatus: detected }, global }),
      mount(NPUDetailsPanel, { props: { node: node('sparse'), npuStatus: detected, open: true }, global }),
      mount(NPUWorkerMonitor, { global }),
    ]
    await flushPromises()

    for (const view of views) {
      expect(view.text().includes(en.fleet.takesNoTasks)).toBe(said)
      view.unmount()
    }
  })

  it('asks the worker again when the details are refreshed', async () => {
    const wrapper = mount(NPUDetailsPanel, {
      props: { node: node('sparse'), npuStatus: status({}), open: true },
      global,
    })
    await flushPromises()
    expect(wrapper.text()).toContain(en.fleet.nPUDetailsPanel.detected)
    expect(wrapper.text()).toContain(NOT_REPORTED)

    const refresh = wrapper.findAll('button').find((b) => b.text().includes(en.fleet.nPUDetailsPanel.refreshStatus))
    await refresh!.trigger('click')
    await flushPromises()

    expect(store.triggerNpuDetection).toHaveBeenCalledWith('sparse')
    expect(store.fetchNpuStatus).toHaveBeenCalledWith('sparse')
    wrapper.unmount()
  })
})
