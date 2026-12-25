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
import { computed, ref } from 'vue'

vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/config/AppConfig.js', () => ({
  default: { getServiceUrl: vi.fn(async () => 'http://backend.test') },
}))
const apiGet = vi.hoisted(() => vi.fn())
const apiPost = vi.hoisted(() => vi.fn())
const apiCall = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { get: apiGet, post: apiPost, call: apiCall } }))
// The live security score is a polled background task; record what it was started with.
const startTask = vi.hoisted(() => vi.fn(async () => null))
vi.mock('@/composables/useTaskLoader', async () => {
  const { ref } = await import('vue')
  return {
    useTaskLoader: (url: string) => ({
      data: ref(null),
      loading: ref(false),
      error: ref(''),
      load: (...args: unknown[]) => (startTask as (...a: unknown[]) => unknown)(url, ...args),
    }),
  }
})

import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { useCodeIntelligence } from '@/composables/useCodeIntelligence'
import { useCodeIntelAnalysis } from '../useCodeIntelAnalysis'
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
    sourceIdQuery: computed((): Record<string, string> => (withSourceId === scoped ? { source_id: 'atlas' } : {})),
    withSourceId,
    t: (key: string) => key,
    notify,
  } as unknown as UseCodeIntelAnalysisDeps
  return { deps, notify, scores: useCodeIntelScores(deps), smells: useCodeSmellAnalysis(deps) }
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
    apiCall.mockReset()
    apiPost.mockReset()
    startTask.mockClear()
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

  it('the live security score is started with the source alone', async () => {
    await setup(unscoped).scores.loadSecurityScore()
    expect(startTask).not.toHaveBeenCalled()

    await setup(scoped).scores.loadSecurityScore()
    expect(startTask).toHaveBeenCalledTimes(1)
    const [url, body, query] = startTask.mock.calls[0] as unknown[]
    expect(url).toMatch(/\/code-intelligence\/security\/score$/)
    expect(body).toBeUndefined()
    expect(query).toEqual({ source_id: 'atlas' })
  })

  it('reads the findings fields the routes really send, and sends no path as code', async () => {
    const found = { severity: 'high', file_path: 'a.py', line_start: 7, description: 'what', current_code: 'x()' }
    const payloads: Record<string, unknown> = {
      security: { findings: [{ ...found, vulnerability_type: 'v', recommendation: 'fix s', owasp_category: 'A03' }] },
      performance: { findings: [{ ...found, issue_type: 'p', recommendation: 'fix p', estimated_impact: 'slow' }] },
      redis: { optimizations: [{ ...found, optimization_type: 'r', suggestion: 'fix r' }] },
    }
    mockedFetch.mockImplementation(async (url) => {
      const kind = /code-intelligence\/(\w+)\/analyze/.exec(String(url))?.[1] ?? ''
      return new Response(JSON.stringify({ status: 'success', ...(payloads[kind] as object) }), { status: 200 })
    })
    const analysis = useCodeIntelAnalysis(setup(scoped).deps)

    await analysis.runCodeIntelligenceAnalysis()

    expect(analysis.codeIntelSecurityFindings.value[0]).toMatchObject({ line_number: 7, remediation: 'fix s' })
    expect(analysis.codeIntelPerformanceFindings.value[0]).toMatchObject({ line_number: 7, estimated_impact: 'slow' })
    expect(analysis.codeIntelRedisFindings.value[0]).toMatchObject({ line_number: 7, recommendation: 'fix r' })
    expect(analysis.codeIntelTotalFindings.value).toBe(3)
    expect(apiPost).not.toHaveBeenCalled()
  })

  it('is busy for the whole run and ignores a second call', async () => {
    const release: Array<() => void> = []
    // Setup itself reads the env-analysis default model (#15502); only the findings routes are held open.
    const answer = () => new Response('{"status":"success"}', { status: 200 })
    mockedFetch.mockImplementation((url) =>
      String(url).includes('/code-intelligence/')
        ? new Promise((resolve) => release.push(() => resolve(answer())))
        : Promise.resolve(answer()),
    )
    const findingsCalls = () => mockedFetch.mock.calls.filter(([url]) => String(url).includes('/code-intelligence/'))
    const analysis = useCodeIntelAnalysis(setup(scoped).deps)

    const run = analysis.runCodeIntelligenceAnalysis()
    await vi.waitFor(() => expect(release).toHaveLength(3))
    expect(analysis.codeIntelLoading.value).toBe(true)
    await analysis.runCodeIntelligenceAnalysis()
    expect(findingsCalls()).toHaveLength(3)
    expect(analysis.codeIntelLoading.value).toBe(true)

    release.forEach((finish) => finish())
    await run
    expect(analysis.codeIntelLoading.value).toBe(false)
  })

  it.each([
    ['one', ['security'], 'analytics.codebase.notify.codeIntelPartial', 'warning'],
    ['every', ['security', 'performance', 'redis'], 'analytics.codebase.notify.codeIntelFailed', 'error'],
  ])('when %s findings load fails the run does not claim completion', async (_label, failing, key, level) => {
    mockedFetch.mockImplementation(async (url) => {
      const failed = failing.some((kind) => String(url).includes(`/${kind}/analyze`))
      return new Response('{"status":"success"}', { status: failed ? 500 : 200 })
    })
    const context = setup(scoped)
    const analysis = useCodeIntelAnalysis(context.deps)

    await analysis.runCodeIntelligenceAnalysis()

    expect(context.notify.mock.calls).toEqual([[key, level]])
    expect(analysis.codeIntelLoading.value).toBe(false)
  })

  it('the Redis card gets no file count when the server sends none, instead of a made-up zero', async () => {
    mockedFetch.mockImplementation(
      async () => new Response('{"status":"success","health_score":80,"grade":"B","total_optimizations":3}', { status: 200 }),
    )
    const { scores } = setup(scoped)
    await scores.loadRedisHealth()
    expect(scores.redisHealth.value).toMatchObject({ redis_health_score: 80, total_issues: 3 })
    expect(scores.redisHealth.value?.total_files).toBeUndefined()
  })

  it('the health score refresh sends the source, and skips the request without one', async () => {
    apiCall.mockResolvedValue({
      health_score: 90,
      files_analyzed: 12,
      severity_breakdown: { critical: 1, high: 2 },
      timestamp: '2026-12-24T00:00:00Z',
    })
    await useCodeIntelligence({ withSourceId: unscoped }).getHealthScore()
    expect(apiCall).not.toHaveBeenCalled()

    const intel = useCodeIntelligence({ withSourceId: scoped })
    await intel.getHealthScore()
    expect(apiCall.mock.calls).toEqual([
      ['get', '/api/code-intelligence/health-score', { query: { source_id: 'atlas' } }],
    ])
    // The panel reads these names; the route sends files_analyzed and severity_breakdown.
    expect(intel.healthScore.value).toMatchObject({
      health_score: 90,
      total_files: 12,
      issues_count: { critical: 1, high: 2, medium: 0, low: 0 },
    })
  })
})
