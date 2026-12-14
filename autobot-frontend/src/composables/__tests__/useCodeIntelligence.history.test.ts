// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * A history list response older than the newest request, or older than a successful delete, never writes the
 * list: a slow response must not bring a deleted row back (#18748).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ get: vi.fn(), call: vi.fn(), delete: vi.fn() }))

vi.mock('@/utils/ApiClient', () => ({ default: api }))
vi.mock('@/config/ssot-config', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/config/ssot-config')>()),
  getApiBase: () => 'http://backend.test/api',
}))

import { useCodeIntelligence } from '../useCodeIntelligence'

const row = (id: string) => ({ id, filename: `${id}.py`, language: 'python', quality_score: 90 })

function deferred<T>() {
  let resolve: (value: T) => void = () => {}
  const promise = new Promise<T>(res => { resolve = res })
  return { promise, resolve }
}

describe('useCodeIntelligence history ordering (#18748)', () => {
  beforeEach(() => { api.get.mockReset(); api.call.mockReset(); api.delete.mockReset() })

  it('does not restore a deleted row from a list response sent before the delete', async () => {
    const slow = deferred<{ analyses: unknown[] }>()
    api.get.mockReturnValueOnce(slow.promise)
    api.delete.mockResolvedValue({})
    const ci = useCodeIntelligence()
    ci.analysisHistory.value = [row('a1') as never, row('a2') as never]
    const refresh = ci.getAnalysisHistory()
    await ci.deleteAnalysis('a1')
    slow.resolve({ analyses: [row('a1'), row('a2')] })
    await refresh
    expect(ci.analysisHistory.value.map(a => a.id)).toEqual(['a2'])
  })

  it('lets only the newest of two overlapping list requests write the list', async () => {
    const older = deferred<{ analyses: unknown[] }>()
    const newer = deferred<{ analyses: unknown[] }>()
    api.get.mockReturnValueOnce(older.promise).mockReturnValueOnce(newer.promise)
    const ci = useCodeIntelligence()
    const first = ci.getAnalysisHistory()
    const second = ci.getAnalysisHistory()
    newer.resolve({ analyses: [row('n1')] })
    await second
    older.resolve({ analyses: [row('o1')] })
    await first
    expect(ci.analysisHistory.value.map(a => a.id)).toEqual(['n1'])
  })

  it('does not let a trends response sent before a delete overwrite the newer trends', async () => {
    const slow = deferred<{ trends: unknown[] }>()
    api.call.mockReturnValueOnce(slow.promise).mockResolvedValueOnce({ trends: [{ day: 'new' }] })
    api.delete.mockResolvedValue({})
    const ci = useCodeIntelligence()
    const stale = ci.getTrends()
    await ci.deleteAnalysis('a1')
    await ci.getTrends()
    slow.resolve({ trends: [{ day: 'old' }] })
    await stale
    expect(ci.trends.value).toEqual([{ day: 'new' }])
  })

  it('lets only the newest of two overlapping trends requests write the trends', async () => {
    const older = deferred<{ trends: unknown[] }>()
    api.call.mockReturnValueOnce(older.promise).mockResolvedValueOnce({ trends: [{ day: 'new' }] })
    const ci = useCodeIntelligence()
    const first = ci.getTrends()
    await ci.getTrends()
    older.resolve({ trends: [{ day: 'old' }] })
    await first
    expect(ci.trends.value).toEqual([{ day: 'new' }])
    expect(api.call).toHaveBeenCalledWith('get', '/api/code-intelligence/trends', { query: { days: 30 } })
  })

  it('ignores the failure of a history request a newer one superseded', async () => {
    let failOlder: (reason: Error) => void = () => {}
    const older = new Promise<never>((_, reject) => { failOlder = reject })
    api.get.mockReturnValueOnce(older).mockResolvedValueOnce({ analyses: [row('n1')] })
    const ci = useCodeIntelligence()
    const first = ci.getAnalysisHistory()
    await ci.getAnalysisHistory()
    failOlder(new Error('stale history failure'))
    await first
    expect(ci.errors.value).toEqual([])
    expect(ci.analysisHistory.value.map(a => a.id)).toEqual(['n1'])
  })

  it('ignores the failure of a trends request a newer one superseded', async () => {
    let failOlder: (reason: Error) => void = () => {}
    const older = new Promise<never>((_, reject) => { failOlder = reject })
    api.call.mockReturnValueOnce(older).mockResolvedValueOnce({ trends: [{ day: 'new' }] })
    const ci = useCodeIntelligence()
    const first = ci.getTrends()
    await ci.getTrends()
    failOlder(new Error('stale trends failure'))
    await first
    expect(ci.errors.value).toEqual([])
    expect(ci.trends.value).toEqual([{ day: 'new' }])
  })

  it('still reports the failure of the newest request', async () => {
    api.get.mockRejectedValueOnce(new Error('history down'))
    const ci = useCodeIntelligence()
    await ci.getAnalysisHistory()
    expect(ci.errors.value).toEqual(['history down'])
  })
})
