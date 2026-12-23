// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The code-intelligence panels name a registered source and never a path (#23164).
 *
 * The routes answer 422 without `source_id`, so with no source selected nothing is requested.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/config/AppConfig.js', () => ({
  default: { getServiceUrl: vi.fn(async () => 'http://backend.test') },
}))
const apiGet = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { get: apiGet } }))

import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { useCodeIntelligence } from '@/composables/useCodeIntelligence'
import { useCodeIntelScores } from '../useCodeIntelScores'
import { useCodeSmellAnalysis } from '../useCodeSmellAnalysis'
import type { UseCodeIntelAnalysisDeps } from '../codeIntelTypes'

const mockedFetch = vi.mocked(fetchWithAuth)
const scoped = (url: string) => `${url}${url.includes('?') ? '&' : '?'}source_id=atlas`
const unscoped = (url: string) => url

function setup(withSourceId: (url: string) => string) {
  const notify = vi.fn()
  const deps = {
    rootPath: ref('/srv/another-tree'),
    withSourceId,
    t: (key: string) => key,
    notify,
  } as unknown as UseCodeIntelAnalysisDeps
  return { notify, scores: useCodeIntelScores(deps), smells: useCodeSmellAnalysis(deps) }
}

async function loadEverything({ scores, smells }: ReturnType<typeof setup>) {
  await scores.loadPerformanceScore()
  await scores.loadRedisHealth()
  await scores.loadSecurityFindings()
  await scores.loadPerformanceFindings()
  await scores.loadRedisOptimizations()
  await smells.runCodeSmellAnalysis()
  await smells.getCodeHealthScore()
}

describe('code-intelligence source scoping (#23164)', () => {
  beforeEach(() => {
    apiGet.mockReset()
    mockedFetch.mockReset()
    mockedFetch.mockImplementation(async () => new Response('{"status":"success"}', { status: 200 }))
  })

  it('sends the selected source and no path', async () => {
    await loadEverything(setup(scoped))

    expect(mockedFetch.mock.calls.map(([url]) => url)).toEqual(
      [
        'performance/score',
        'redis/health-score',
        'security/analyze',
        'performance/analyze',
        'redis/analyze',
        'analyze',
        'health-score',
      ].map((route) => `http://backend.test/api/code-intelligence/${route}?source_id=atlas`),
    )
    for (const [, init] of mockedFetch.mock.calls) {
      expect(String((init as RequestInit).body ?? '')).not.toContain('path')
    }
  })

  it('requests nothing without a source, and the button actions say why', async () => {
    const context = setup(unscoped)
    await loadEverything(context)

    expect(mockedFetch).not.toHaveBeenCalled()
    expect(context.notify.mock.calls).toEqual([
      ['analytics.codebase.impact.needsSource', 'warning'],
      ['analytics.codebase.impact.needsSource', 'warning'],
    ])
  })

  it('the health score refresh sends the source, and skips the request without one', async () => {
    apiGet.mockResolvedValue({ health_score: 90 })
    await useCodeIntelligence({ withSourceId: unscoped }).getHealthScore()
    expect(apiGet).not.toHaveBeenCalled()

    await useCodeIntelligence({ withSourceId: scoped }).getHealthScore()
    expect(apiGet).toHaveBeenCalledTimes(1)
    expect(apiGet.mock.calls[0][0]).toMatch(/\/code-intelligence\/health-score\?source_id=atlas$/)
  })
})
