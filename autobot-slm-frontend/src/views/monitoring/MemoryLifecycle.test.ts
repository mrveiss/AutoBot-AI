// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * MemoryLifecycle (#12632, #14888): the three sections from one read, the prune table that says it
 * deletes nothing, pruning that is off said out loud, and a cause for every way a node can fail.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import MemoryLifecycle from './MemoryLifecycle.vue'
import CONTRACT from '@/types/generated/api.ts?raw'
import { CAUSE_KEYS, HTTP_STATUS_KEYS, causeKey, type NodeMemoryLifecycle } from '@/composables/useMemoryLifecycleApi'
import en from '@/locales/en.json'

const client = vi.hoisted(() => ({ getContract: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ slmApiClient: client, default: client }))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const L = en.monitoring.memoryLifecycle

const fact = (fact_id: string, effective_score: number | null) => ({ fact_id, effective_score, quality_score: 0.5, access_count: 3, last_accessed: null })

function aNode(overrides: Partial<NodeMemoryLifecycle> = {}): NodeMemoryLifecycle {
  return {
    node: 'https://node',
    degraded: false,
    error: null,
    http_status: null,
    reinforcement: { hot: [fact('hot-fact', 0.91)], cold: [fact('cold-fact', null)], facts_read: 2, scan_limit_reached: false },
    decay: {
      last_run: null,
      last_run_unavailable: false,
      config: { epoch_set: true, only_reports: false, quality_floor: 0.1, max_age_days: 90, max_per_run: 50, scan_limit: 1000 },
      prune_candidates: 1,
      prune_preview: [{ fact_id: 'dying-fact', reasons: ['quality 0.01 below floor 0.10', 'never recalled'] }],
    },
    ...overrides,
  }
}

let wrapper: VueWrapper | undefined
const byId = (id: string) => wrapper!.find(`[data-testid="${id}"]`)

async function show(...nodes: NodeMemoryLifecycle[]): Promise<void> {
  client.getContract.mockResolvedValue({ nodes, degraded: nodes.some((n) => n.degraded) })
  wrapper = mount(MemoryLifecycle, { global: { plugins: [i18n] } })
  await flushPromises()
}

beforeEach(() => {
  client.getContract.mockReset()
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
})

describe('MemoryLifecycle', () => {
  it('shows used facts, cold facts and the prune preview from one read', async () => {
    await show(aNode())
    expect(client.getContract).toHaveBeenCalledTimes(1)
    expect(client.getContract).toHaveBeenCalledWith('/api/memory/lifecycle')
    expect(byId('slm-memory-hot').text()).toContain('hot-fact')
    expect(byId('slm-memory-hot').text()).toContain('0.91')
    expect(byId('slm-memory-cold').text()).toContain('cold-fact')
    expect(byId('slm-memory-cold').text()).toContain(L.notReported)
    expect(byId('slm-memory-prune').text()).toContain('quality 0.01 below floor 0.10; never recalled')
  })

  it('says that the prune table deletes nothing, also when it is empty', async () => {
    const node = aNode()
    await show({ ...node, decay: { ...node.decay, prune_candidates: 0, prune_preview: [] } })
    expect(byId('slm-memory-dry-run').text()).toContain(L.prune.dryRun)
    expect(byId('slm-memory-prune').text()).toContain(L.prune.empty)
  })

  it.each([
    [false, true, L.decay.pruningOff],
    [true, false, L.decay.pruningDeletes],
    [null, false, L.notReported],
  ])('says whether pruning is off (epoch_set %s)', async (epoch_set, notice, text) => {
    const node = aNode()
    await show({ ...node, decay: { ...node.decay, config: { ...node.decay.config, epoch_set } } })
    expect(byId('slm-memory-pruning-off').exists()).toBe(notice)
    expect(byId('slm-memory-prune').exists()).toBe(!notice)
    expect(byId('slm-memory-stat-pruning').text()).toContain(text)
  })

  it.each([
    [true, L.prune.modeReports, L.decay.pruningReports, false],
    [false, L.prune.modeDeletes, L.decay.pruningDeletes, true],
    [null, L.prune.modeUnknown, L.decay.pruningPossible, true],
  ])('says whether the nightly run deletes (only_reports %s)', async (only_reports, text, stat, refuses) => {
    const node = aNode()
    await show({ ...node, decay: { ...node.decay, prune_candidates: 51, config: { ...node.decay.config, only_reports } } })
    expect(byId('slm-memory-mode').text()).toContain(text)
    expect(byId('slm-memory-stat-pruning').text()).toContain(stat)
    expect(byId('slm-memory-refused').exists()).toBe(refuses)
  })

  it('says when the lists cover only the first facts that were read', async () => {
    const node = aNode()
    await show(node)
    expect(byId('slm-memory-scan-limit').exists()).toBe(false)
    wrapper!.unmount()
    await show({ ...node, reinforcement: { ...node.reinforcement, facts_read: 5000, scan_limit_reached: true } })
    expect(byId('slm-memory-scan-limit').text()).toContain('5000')
  })

  it('tells a prune that never ran from a time that could not be read', async () => {
    const node = aNode()
    await show(node)
    expect(byId('slm-memory-stat-lastRun').text()).toContain(L.decay.never)
    wrapper!.unmount()
    await show({ ...node, decay: { ...node.decay, last_run_unavailable: true } })
    expect(byId('slm-memory-stat-lastRun').text()).toContain(L.notReported)
  })

  it('shows the cause and no tables for a node that could not be read, and the other node in full', async () => {
    await show(aNode({ node: 'https://down', degraded: true, error: 'node_timeout' }), aNode())
    expect(wrapper!.findAll('[data-testid="slm-memory-node"]')).toHaveLength(2)
    expect(byId('slm-memory-cause').text()).toContain(L.causes.timeout)
    expect(wrapper!.findAll('[data-testid="slm-memory-hot"]')).toHaveLength(1)
  })

  it('says that a node answered only in part, shows what came and calls the rest unknown, not empty', async () => {
    const node = aNode({ degraded: true })
    const config = { epoch_set: null, only_reports: null, quality_floor: null, max_age_days: null, max_per_run: null, scan_limit: null }
    await show({ ...node, decay: { ...node.decay, config, prune_candidates: null, prune_preview: [] }, reinforcement: { ...node.reinforcement, cold: [] } })
    expect(byId('slm-memory-partial').exists()).toBe(true)
    expect(byId('slm-memory-hot').text()).toContain('hot-fact')
    for (const part of ['slm-memory-cold', 'slm-memory-prune', 'slm-memory-stat-lastRun']) expect(byId(part).text()).toContain(L.notReported)
    for (const claim of [L.noFacts, L.prune.empty, L.decay.never]) expect(wrapper!.text()).not.toContain(claim)
  })

  it('does not say that nothing would be deleted when the node could not make the preview', async () => {
    const node = aNode()
    await show({ ...node, decay: { ...node.decay, prune_preview: [], prune_candidates: null } })
    expect(byId('slm-memory-prune').text()).toContain(L.notReported)
    expect(byId('slm-memory-prune').text()).not.toContain(L.prune.empty)
  })

  it('says that a run would delete nothing when more facts qualify than it may delete', async () => {
    const node = aNode()
    await show(node)
    expect(byId('slm-memory-refused').exists() || byId('slm-memory-part-shown').exists()).toBe(false)
    wrapper!.unmount()
    await show({ ...node, decay: { ...node.decay, prune_candidates: 51 } })
    expect(byId('slm-memory-refused').text()).toContain('51')
    expect(byId('slm-memory-part-shown').text()).toContain('1 of 51')
  })

  it('shows a failed read as an error, and recovers on Refresh', async () => {
    client.getContract.mockRejectedValue(new HttpError(500, 'x', { detail: 'broken' }))
    wrapper = mount(MemoryLifecycle, { global: { plugins: [i18n] } })
    await flushPromises()
    expect(byId('slm-memory-error').text()).toContain('broken')
    client.getContract.mockResolvedValue({ nodes: [aNode()], degraded: false })
    await byId('slm-memory-refresh').trigger('click')
    await flushPromises()
    expect(byId('slm-memory-error').exists()).toBe(false)
    expect(byId('slm-memory-hot').exists()).toBe(true)
  })

  it('does not bring the last answer back while it reads again after a failure', async () => {
    await show(aNode())
    client.getContract.mockRejectedValue(new HttpError(500, 'x', { detail: 'broken' }))
    await byId('slm-memory-refresh').trigger('click')
    await flushPromises()
    client.getContract.mockReturnValue(new Promise(() => {}))
    await byId('slm-memory-refresh').trigger('click')
    expect(byId('slm-memory-node').exists()).toBe(false)
    expect(byId('slm-memory-loading').exists()).toBe(true)
  })
})

describe('the causes of a failed read (#14888)', () => {
  const declared = /^ *NodeReadFailure: ([^;]+);/m.exec(CONTRACT)?.[1] ?? ''
  const contract = [...declared.matchAll(/"([^"]+)"/g)].map((match) => match[1])
  const texts = L.causes as Record<string, string>

  it('has a text for every cause in the generated contract, each its own', () => {
    expect(contract.length).toBeGreaterThan(5)
    expect(Object.keys(CAUSE_KEYS).sort()).toEqual([...contract].sort())
    const shown = [...Object.values(CAUSE_KEYS), ...Object.values(HTTP_STATUS_KEYS)].map((key) => texts[key])
    expect(shown.every(Boolean)).toBe(true)
    expect(new Set(shown).size).toBe(shown.length)
  })

  it('tells a refused key and an old node apart, and shows any other status with its number', async () => {
    expect(causeKey({ error: 'node_status', http_status: 401 })).toBe('refused')
    expect(causeKey({ error: 'node_status', http_status: 404 })).toBe('tooOld')
    await show(aNode({ degraded: true, error: 'node_status', http_status: 418 }))
    expect(byId('slm-memory-cause').text()).toContain('418')
  })
})
