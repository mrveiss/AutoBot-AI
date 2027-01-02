// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #24631: every load says that it failed, refresh asks for a current answer, and cards hold measured figures. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, ref } from 'vue'

const fetchWithAuth = vi.fn()
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: (...a: unknown[]) => fetchWithAuth(...a) }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getServiceUrl: async () => 'http://backend' } }))
const cachedBug = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { get: cachedBug.get, post: vi.fn(), call: vi.fn() } }))

import { useDashboardLoaders } from '../useDashboardLoaders'
import { useApiEndpointAnalysis } from '../useApiEndpointAnalysis'
import { useEnvironmentAnalysis } from '../useEnvironmentAnalysis'
import { useOwnershipAnalysis } from '../useOwnershipAnalysis'
import { useCrossLanguageAnalysis } from '../useCrossLanguageAnalysis'
import { useCodeSmellAnalysis } from '../useCodeSmellAnalysis'
import { useBugPrediction } from '../useBugPrediction'
import type { UseCodeIntelAnalysisDeps } from '../codeIntelTypes'

const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body, text: async () => '' })
const down = { ok: false, status: 500, json: async () => ({}), text: async () => '' }
const calls = () => fetchWithAuth.mock.calls.map((c) => `${c[1]?.method ?? 'GET'} ${String(c[0])}`)
const serve = (byPath: Record<string, unknown>) =>
  fetchWithAuth.mockImplementation(async (url: string) => {
    const path = Object.keys(byPath).find((p) => url.includes(p))
    return path ? ok(byPath[path]) : down
  })

function deps(source = 's1', path = '/src'): UseCodeIntelAnalysisDeps {
  return {
    rootPath: ref(path),
    sourceIdParam: computed(() => source),
    sourceIdQuery: computed(() => (source ? { source_id: source } : {}) as Record<string, string>),
    withSourceId: (u: string) => (source ? `${u}${u.includes('?') ? '&' : '?'}source_id=${source}` : u),
    analyzing: ref(false),
    t: (key: string) => key,
    showToast: vi.fn(),
    notify: vi.fn(),
  }
}

const loaders = (extra: () => Promise<void>[] = () => []) =>
  useDashboardLoaders({ withSourceId: deps().withSourceId, additionalRefreshCallbacks: extra })

const OVERVIEW = {
  communication_patterns: { total_api_calls: 12, avg_response_time: 0.5 },
  system_health: { status: 'healthy', cpu_usage: 7, memory_usage: 41 },
  usage_statistics: { websocket_usage: { active_connections: 2 } },
}

beforeEach(() => {
  fetchWithAuth.mockReset()
  cachedBug.get.mockReset()
})

describe('overview cards', () => {
  it.each([
    ['loadSystemOverview', 'systemOverviewError'],
    ['loadCommunicationPatterns', 'communicationPatternsError'],
    ['loadCodeQuality', 'codeQualityError'],
    ['loadPerformanceMetrics', 'performanceMetricsError'],
  ] as const)('%s says that it failed', async (load, error) => {
    serve({})
    const page = loaders()
    expect(page[error].value).toBe('')
    await page[load]()
    expect(page[error].value).not.toBe('')
  })

  it('holds the measured figures and a total of calls', async () => {
    serve({
      '/dashboard/overview': OVERVIEW,
      '/api/performance/summary': { total_analyses: 0, average_score: 0, patterns_enabled: 9 },
      '/api/monitoring/status': { uptime_seconds: 0 },
    })
    const page = loaders()
    await page.loadSystemOverview()
    await page.loadPerformanceMetrics()
    expect(page.systemOverview.value).toEqual({
      api_requests_total: 12,
      average_response_time: 500,
      active_connections: 2,
      system_health: 'healthy',
    })
    // No analysis ran and monitoring is off: no score, no uptime, no invented megabytes.
    expect(page.performanceMetrics.value).toEqual({ cpu_usage: 7, memory_percent: 41 })
  })

  it('Communication Patterns holds counted figures, and none when nothing was sent', async () => {
    serve({
      '/communication/patterns': {
        api_patterns: [{ frequency: 9 }, { frequency: 3 }],
        total_api_calls: 12,
        avg_response_time: 0.25,
        unique_endpoints: 2,
        websocket_activity: { join: 4, message: 3 },
      },
    })
    const page = loaders()
    await page.loadCommunicationPatterns()
    expect(page.communicationPatterns.value).toEqual({
      api_calls_total: 12,
      average_response_time: 250,
      websocket_events: 7,
      unique_endpoints: 2,
    })
    serve({ '/communication/patterns': {} })
    await page.loadCommunicationPatterns()
    expect(page.communicationPatterns.value).toEqual({
      api_calls_total: null,
      average_response_time: null,
      websocket_events: null,
      unique_endpoints: null,
    })
  })

  it('Refresh All reads the system overview and every callback', async () => {
    serve({ '/dashboard/overview': OVERVIEW })
    const stored = vi.fn(async () => {})
    const page = loaders(() => [stored()])
    await page.refreshAllMetrics()
    expect(page.systemOverview.value?.api_requests_total).toBe(12)
    expect(stored).toHaveBeenCalled()
  })
})

describe('refresh asks for a current answer', () => {
  it('environment and ownership send refresh=true', async () => {
    serve({})
    await useEnvironmentAnalysis(deps()).loadEnvironmentAnalysis()
    await useOwnershipAnalysis(deps()).loadOwnershipAnalysis()
    const reads = calls().filter((c) => c.includes('refresh=true'))
    expect(reads.some((c) => c.includes('/env-analysis'))).toBe(true)
    expect(reads.some((c) => c.includes('/ownership/analysis'))).toBe(true)
  })

  it('API endpoints rebuild the server cache before reading it', async () => {
    serve({ '/refresh-endpoint-cache': { status: 'success' }, '/endpoint-analysis': { status: 'success', analysis: {} } })
    await useApiEndpointAnalysis(deps()).getApiEndpointCoverage()
    expect(calls().map((c) => c.split('/codebase/')[1])).toEqual([
      'refresh-endpoint-cache?source_id=s1',
      'endpoint-analysis?source_id=s1',
    ])
  })

  it('a failed rebuild is reported and nothing is read', async () => {
    serve({})
    const api = useApiEndpointAnalysis(deps())
    await api.getApiEndpointCoverage()
    expect(api.apiEndpointsError.value).not.toBe('')
    expect(calls()).toHaveLength(1)
  })
})

describe('scans', () => {
  it('a full scan shows that it runs and is not started twice', async () => {
    serve({ '/cross-language/analyze': { status: 'success' } })
    const cross = useCrossLanguageAnalysis(deps())
    const first = cross.runCrossLanguageAnalysis()
    expect(cross.loadingFullScan.value).toBe(true)
    await Promise.all([first, cross.runCrossLanguageAnalysis()])
    expect(calls().filter((c) => c.startsWith('POST'))).toHaveLength(1)
    expect(cross.loadingFullScan.value).toBe(false)
  })

  it('the code smell run hands out its findings', async () => {
    serve({
      '/code-intelligence/analyze': {
        report: { anti_patterns: [{ pattern_type: 'god_class', severity: 'high', file_path: 'a.py', line_number: 4 }] },
      },
    })
    const smells = useCodeSmellAnalysis(deps())
    await smells.runCodeSmellAnalysis()
    expect(smells.codeSmellsRunFindings.value).toMatchObject([
      { smell_type: 'god_class', severity: 'high', file_path: 'a.py', line_number: 4 },
    ])
  })

  it('bug prediction says that the stored read failed', async () => {
    cachedBug.get.mockRejectedValue(new Error('unreachable'))
    const bugs = useBugPrediction(deps())
    await bugs.loadCachedBugPrediction()
    expect(bugs.bugPredictionError.value).toBe('unreachable')
    expect(bugs.loadingBugPrediction.value).toBe(false)
  })

  it('a failed new scan leaves the last bug prediction', async () => {
    cachedBug.get.mockResolvedValue({ status: 'success', files: [], total_files: 5 })
    fetchWithAuth.mockResolvedValue(down)
    const bugs = useBugPrediction(deps())
    await bugs.loadCachedBugPrediction()
    await bugs.loadBugPrediction()
    expect(bugs.bugPredictionError.value).toBeTruthy()
    expect(bugs.bugPredictionAnalysis.value?.total_files).toBe(5)
  })

  it('says when a button cannot run', () => {
    expect(useBugPrediction(deps('')).canRunBugPrediction.value).toBe(false)
    expect(useCodeSmellAnalysis(deps('')).canRunSourceScan.value).toBe(false)
    expect(useOwnershipAnalysis(deps('s1', '')).canRunOwnershipAnalysis.value).toBe(false)
    expect(useEnvironmentAnalysis(deps()).canRunEnvironmentAnalysis.value).toBe(true)
  })
})

describe('#24631: a section is not emptied while it loads again', () => {
  beforeEach(() => { fetchWithAuth.mockReset(); cachedBug.get.mockReset() })

  it('puts the cross-language result in place once its details have arrived', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => { release = resolve })
    fetchWithAuth.mockImplementation(async (url: string) => {
      if (url.includes('/cross-language/summary')) return ok({ status: 'success', summary: { issues: { total: 1 } } })
      await gate
      return ok({ status: 'success', mismatches: [{ id: 'm1' }] })
    })
    const cross = useCrossLanguageAnalysis(deps())
    const read = cross.loadStoredCrossLanguage()
    await vi.waitFor(() => expect(fetchWithAuth.mock.calls.length).toBeGreaterThan(1))
    expect(cross.crossLanguageAnalysis.value).toBeNull()
    expect(cross.loadingCrossLanguage.value).toBe(true)
    release()
    await read
    expect(cross.crossLanguageAnalysis.value?.dto_mismatches).toHaveLength(1)
    expect(cross.loadingCrossLanguage.value).toBe(false)
  })

  it('a stored read of the bug prediction ends the failure of a scan', async () => {
    fetchWithAuth.mockImplementation(async () => down)
    cachedBug.get.mockResolvedValue({ status: 'success', files: [], total_files: 2 })
    const bugs = useBugPrediction(deps())
    await bugs.loadBugPrediction()
    expect(bugs.bugPredictionError.value).toBeTruthy()
    await bugs.loadCachedBugPrediction()
    expect(bugs.bugPredictionError.value).toBeNull()
  })
})

describe('#24631: a failed read replaces nothing', () => {
  beforeEach(() => { fetchWithAuth.mockReset() })

  it('keeps the code quality figures when none of its reads answers', async () => {
    serve({ '/api/quality/health-score': { status: 'success', overall: 70, breakdown: {} } })
    const page = loaders()
    await page.loadCodeQuality()
    const shown = page.codeQuality.value
    serve({})
    await page.loadCodeQuality()
    expect(shown).not.toBeNull()
    expect(page.codeQuality.value).toEqual(shown)
  })

  it('keeps a cross-language list it could not read again, and names it unread', async () => {
    const summary = { status: 'success', summary: { issues: { total: 1 } } }
    const rows = { status: 'success', mismatches: [{ id: 'm1' }] }
    serve({ '/cross-language/summary': summary, '/cross-language/dto-mismatches': rows })
    const cross = useCrossLanguageAnalysis(deps())
    await cross.loadStoredCrossLanguage()
    serve({ '/cross-language/summary': summary })
    await cross.loadStoredCrossLanguage()
    expect(cross.crossLanguageAnalysis.value?.dto_mismatches).toHaveLength(1)
    expect(cross.crossLanguageAnalysis.value?.unread_sections).toContain('dto_mismatches')
  })
})
