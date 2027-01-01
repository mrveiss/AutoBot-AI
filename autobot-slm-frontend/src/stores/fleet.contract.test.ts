// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #21849: a failed request is thrown and recorded, never returned as "nothing"; a change that
 * succeeded is not reported as failed; and a read that was overtaken writes nothing.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { HttpError } from '@autobot/ui'
import type { SLMNode } from '@/types/slm'
import { useFleetStore } from './fleet'

const api = vi.hoisted(() => ({
  getNodes: vi.fn(),
  getNode: vi.fn(),
  deleteNode: vi.fn(),
  getNpuNodes: vi.fn(),
  getNpuStatus: vi.fn(),
  assignNpuRole: vi.fn(),
  triggerNpuDetection: vi.fn(),
  updateNpuWorkerConfig: vi.fn(),
  getCertificateStatus: vi.fn(),
  renewCertificate: vi.fn(),
  deployCertificate: vi.fn(),
  applyUpdates: vi.fn(),
  checkUpdates: vi.fn(),
  getFleetUpdateSummary: vi.fn(),
}))

vi.mock('@/composables/useSlmApi', () => ({ useSlmApi: () => api }))

const node = (id: string, extra: Partial<SLMNode> = {}): SLMNode =>
  ({ node_id: id, hostname: `host-${id}`, ip_address: 'n/a', status: 'online', roles: [], ...extra }) as SLMNode

const checked = { updates: [], total: 2, code_update_available: false, code_status: 'up_to_date' }

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => { resolve = done })
  return { promise, resolve }
}

async function loaded(...list: SLMNode[]) {
  const store = useFleetStore()
  api.getNodes.mockResolvedValueOnce(list)
  await store.fetchNodes()
  return store
}

beforeEach(() => {
  setActivePinia(createPinia())
  Object.values(api).forEach((mock) => mock.mockReset())
})

describe('a failed request is not an empty answer', () => {
  it.each([
    ['fetchNpuNodes', () => api.getNpuNodes, []],
    ['triggerNpuDetection', () => api.triggerNpuDetection, ['a']],
    ['updateNpuWorkerConfig', () => api.updateNpuWorkerConfig, ['a', {}]],
    ['fetchFleetUpdateSummary', () => api.getFleetUpdateSummary, []],
  ] as const)('%s throws the request error and records the server reason', async (action, mock, args) => {
    const failure = new HttpError(503, undefined, { detail: 'database is busy' })
    mock().mockRejectedValue(failure)
    const store = useFleetStore()
    await expect((store[action] as (...a: unknown[]) => Promise<unknown>)(...args)).rejects.toBe(failure)
    expect(store.error).toBe('database is busy')
  })

  it('uses its own translated text when the server gave no reason', async () => {
    api.getNpuNodes.mockRejectedValue(new HttpError(500))
    const store = useFleetStore()
    await expect(store.fetchNpuNodes()).rejects.toThrow('HTTP 500')
    expect(store.error).toBe('Could not load the NPU workers')
  })

  it('answers null for a node the server has no certificate for, and throws for anything else', async () => {
    const store = useFleetStore()
    api.getCertificateStatus.mockRejectedValueOnce(new HttpError(404))
    await expect(store.checkNodeCertificate('a')).resolves.toBeNull()
    expect(store.error).toBeNull()
    api.getCertificateStatus.mockRejectedValueOnce(new HttpError(500))
    await expect(store.checkNodeCertificate('a')).rejects.toThrow('HTTP 500')
  })
})

describe('a change that succeeded is not reported as failed', () => {
  it.each([
    ['renewNodeCertificate', () => api.renewCertificate, () => api.getCertificateStatus],
    ['deployNodeCertificate', () => api.deployCertificate, () => api.getCertificateStatus],
  ] as const)('%s resolves when only the read after it fails', async (action, change, read) => {
    change().mockResolvedValue({})
    read().mockRejectedValue(new Error('gateway timeout'))
    const store = useFleetStore()
    await expect(store[action]('a')).resolves.toBeUndefined()
    expect(store.refreshError).toContain('gateway timeout')
    expect(store.error).toBeNull()
  })

  it('applyNodeUpdates answers what was applied when both reads fail', async () => {
    api.applyUpdates.mockResolvedValue({ applied_updates: ['u1'], failed_updates: [] })
    api.checkUpdates.mockRejectedValue(new Error('down'))
    api.getNode.mockRejectedValue(new Error('down'))
    const store = useFleetStore()
    await expect(store.applyNodeUpdates('a', ['u1'])).resolves.toEqual({ applied: ['u1'], failed: [] })
    expect(store.refreshError).toContain('down')
  })

  it('a refused change still throws', async () => {
    api.renewCertificate.mockRejectedValue(new Error('no authority'))
    const store = useFleetStore()
    await expect(store.renewNodeCertificate('a')).rejects.toThrow('no authority')
    expect(store.refreshError).toBeNull()
  })

  it('assignNpuRole keeps the role when the status read fails', async () => {
    const store = await loaded(node('a'))
    api.assignNpuRole.mockResolvedValue({ success: true, message: 'ok', detection_triggered: true })
    api.getNpuStatus.mockRejectedValue(new Error('down'))
    await expect(store.assignNpuRole('a')).resolves.toMatchObject({ roles: ['npu-worker'] })
    expect(store.refreshError).toContain('down')
  })
})

describe('overtaken reads write nothing', () => {
  it.each([
    ['$reset', (store: ReturnType<typeof useFleetStore>) => store.$reset()],
    ['clearNodeCache', (store: ReturnType<typeof useFleetStore>) => store.clearNodeCache('a')],
  ])('a read under way does not refill the cache after %s', async (_name, clear) => {
    const read = deferred<unknown>()
    api.getCertificateStatus.mockReturnValue(read.promise)
    const store = useFleetStore()
    const pending = store.checkNodeCertificate('a')
    clear(store)
    read.resolve({ cert_id: 'c1' })
    await pending
    expect(store.certificateStatus.has('a')).toBe(false)
  })

  it('a live check made while the summary was read stays, also for a node the summary lacks', async () => {
    const read = deferred<unknown>()
    api.getFleetUpdateSummary.mockReturnValue(read.promise)
    api.checkUpdates.mockResolvedValue(checked)
    const store = await loaded(node('a'))
    const pending = store.fetchFleetUpdateSummary()
    await store.checkNodeUpdates('a')
    read.resolve({ nodes: [], total_system_updates: 0, total_code_updates: 0, nodes_needing_updates: 0 })
    await pending
    expect(store.getNodeUpdateSummary('a')).toMatchObject({ hostname: 'host-a', system_updates: 2 })
    expect(store.nodesNeedingUpdates).toBe(1)
  })
})

describe('what is held follows the node list (b95f032629)', () => {
  it('a refresh re-resolves the selection, and clears it for a node that is gone', async () => {
    const store = await loaded(node('a'), node('b'))
    store.selectNode('a')
    api.getNodes.mockResolvedValueOnce([node('a', { hostname: 'renamed' })])
    await store.fetchNodes()
    expect(store.selectedNode?.hostname).toBe('renamed')
    api.getNodes.mockResolvedValueOnce([node('b')])
    await store.fetchNodes()
    expect(store.selectedNode).toBeNull()
  })

  it('deleteNode drops the NPU status and worker settings of that node only', async () => {
    const store = await loaded(node('a'), node('b'))
    for (const id of ['a', 'b']) {
      store.npuCapabilities.set(id, {} as never)
      store.npuWorkerConfigs.set(id, {} as never)
    }
    api.deleteNode.mockResolvedValue(undefined)
    await store.deleteNode('a')
    expect([...store.npuCapabilities.keys(), ...store.npuWorkerConfigs.keys()]).toEqual(['b', 'b'])
  })

  it('counts a failed enrollment (`unhealthy`) as unhealthy, not offline', async () => {
    const store = await loaded(node('a', { status: 'unhealthy' as never }), node('b', { status: 'offline' }))
    expect(store.fleetSummary).toMatchObject({ unhealthy_nodes: 1, offline_nodes: 1 })
  })
})

describe('a list read after a change (#21849)', () => {
  it('is marked as such, so the shell tells it once', async () => {
    const store = useFleetStore()
    api.getNodes.mockRejectedValue(new Error('down'))
    await store.reloadNodes()
    expect([store.nodesError, store.nodesErrorAfterChange]).toEqual(['down', true])
    await expect(store.fetchNodes()).rejects.toThrow('down')
    expect(store.nodesErrorAfterChange).toBe(false)
  })
})
