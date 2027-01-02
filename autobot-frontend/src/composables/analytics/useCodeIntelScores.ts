// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useCodeIntelScores
 *
 * Security, performance, and Redis health scores plus detailed findings
 * and toggle logic. Extracted from useCodeIntelAnalysis (Issue #2260).
 * Migrated from useAnalyticsFetch to useFetchEndpoint (Issue #5208).
 *
 * The score and findings routes answer for one registered source (#23164): each
 * is scoped by `source_id`, so nothing is requested when none is selected.
 *
 * #5235 additionally routes the two remaining hand-rolled fetchers
 * (`loadRedisHealth`, `loadCachedSecurityScore`) through `useFetchEndpoint`,
 * using the new `onResponse` hook for 504 / `detail` error extraction.
 * The file no longer imports `fetchWithAuth` or `appConfig`.
 */

import { computed, ref, type Ref } from 'vue'
import i18n from '@/i18n'
import { useBackgroundTask } from '@/composables/useBackgroundTask'
import { useTaskLoader } from '@/composables/useTaskLoader'
import { useFetchEndpoint } from '@/composables/api/useFetchEndpoint'
import { useCachedSecurityScore } from '@/composables/analytics/useCachedSecurityScore'
import { followGoingRun } from './resultTimes'
import { buildFindingsExport, type FindingsList, type FindingsRunMeta } from './resultExports'
import { createLogger } from '@/utils/debugUtils'
import type {
  UseCodeIntelAnalysisDeps,
  SecurityScoreResult,
  PerformanceScoreResult,
  RedisHealthResult,
  SecurityFindingDetail,
  PerformanceFindingDetail,
  RedisOptimization,
} from './codeIntelTypes'
import { getApiBase } from '@/config/ssot-config'
import type { components } from '@/types/generated/api'

const logger = createLogger('useCodeIntelScores')

type Schemas = components['schemas']

interface PerfScoreRaw {
  status: string
  timestamp?: string
  source_id?: string
  performance_score?: number
  grade?: string
  status_message?: string
  total_issues?: number
  files_analyzed?: number
  severity_breakdown?: Record<string, number>
  issue_type_breakdown?: Record<string, number>
}

interface RedisHealthRaw {
  status: string
  timestamp?: string
  source_id?: string
  health_score?: number
  redis_health_score?: number
  grade?: string
  status_message?: string
  total_files?: number
  total_issues?: number
  total_optimizations?: number
  files_with_issues?: number
}

// The stored answers of these routes have the same shape, so they are mapped here too (#20491).
export const toPerformanceScore = (r: PerfScoreRaw): PerformanceScoreResult | null =>
  r.status === 'success'
    ? {
        performance_score: r.performance_score ?? 0,
        grade: r.grade ?? 'N/A',
        status_message: r.status_message ?? '',
        total_issues: r.total_issues ?? 0,
        files_analyzed: r.files_analyzed ?? 0,
        severity_breakdown: r.severity_breakdown ?? {},
        issue_type_breakdown: r.issue_type_breakdown ?? {},
        ran_at: r.timestamp,
        source_id: r.source_id,
      }
    : null

export const toRedisHealth = (r: RedisHealthRaw): RedisHealthResult | null =>
  r.status === 'success'
    ? {
        redis_health_score: r.health_score ?? r.redis_health_score ?? 0,
        grade: r.grade || 'N/A',
        status_message: r.status_message || '',
        total_files: r.total_files,
        total_issues: r.total_optimizations || r.total_issues || 0,
        files_with_issues: r.files_with_issues || 0,
        ran_at: r.timestamp,
        source_id: r.source_id,
      }
    : null

const findingRows = <T>(status: string, rows?: T[]): T[] => (status === 'success' ? (rows ?? []) : [])

interface StoredFindings {
  status: string
  source_id?: string
  timestamp?: string
  total_findings?: number
  findings?: unknown[]
  optimizations?: unknown[]
  summary?: { files_analyzed?: number; total_optimizations?: number }
}

export function useCodeIntelScores(deps: UseCodeIntelAnalysisDeps) {
  const { sourceIdQuery, withSourceId } = deps

  // --- Security score (useTaskLoader — polling, different pattern) ---
  const { follow: _followSecurityScoreTask } = useBackgroundTask(`${getApiBase()}/code-intelligence/security/score`)

  const {
    data: securityScore,
    loading: loadingSecurityScore,
    error: liveSecurityScoreError,
    load: _loadSecurityScoreTask,
  } = useTaskLoader<SecurityScoreResult>(
    `${getApiBase()}/code-intelligence/security/score`,
    (r) => {
      if (r.status === 'success') {
        return {
          security_score: (r.security_score as number) || 0,
          grade: (r.grade as string) || 'N/A',
          risk_level: (r.risk_level as string) || 'unknown',
          status_message: (r.status_message as string) || '',
          total_findings: (r.total_findings as number) || 0,
          critical_issues: (r.critical_issues as number) || 0,
          high_issues: (r.high_issues as number) || 0,
          files_analyzed: (r.files_analyzed as number) || 0,
          severity_breakdown:
            (r.severity_breakdown as Record<string, number>) || {},
          owasp_breakdown:
            (r.owasp_breakdown as Record<string, number>) || {},
          ran_at: (r.completed_at ?? r.timestamp) as string | undefined,
          source_id: r.source_id as string | undefined,
        }
      }
      return undefined
    },
  )

  // --- Performance score (GET, source-scoped) ---

  const performanceScoreEndpoint = useFetchEndpoint<
    PerfScoreRaw,
    PerformanceScoreResult
  >({
    path: '/api/code-intelligence/performance/score',
    scopeToSource: true,
    requireSource: true,
    pickData: toPerformanceScore,
  }, { withSourceId })

  // --- Redis health (#5235: migrated via useFetchEndpoint `onResponse`) ---

  const redisHealthEndpoint = useFetchEndpoint<RedisHealthRaw, RedisHealthResult>(
    {
      path: '/api/code-intelligence/redis/health-score',
      scopeToSource: true,
      requireSource: true,
      label: 'Redis health endpoint',
      pickData: toRedisHealth,
      onNoData: () =>
        logger.debug('No Redis health data - run indexing first'),
      onResponse: async (response) => {
        if (response.status === 504) {
          return 'Analysis timed out -- codebase too large for real-time scan'
        }
        const detail = (await response.json().catch(() => null)) as
          | { detail?: string }
          | null
        return detail?.detail
      },
    },
    { withSourceId },
  )

  const redisHealth = redisHealthEndpoint.data
  const loadingRedisHealth = redisHealthEndpoint.loading
  const redisHealthError = redisHealthEndpoint.error

  // --- Detailed findings (POST with body factory) ---

  // What each list's run said about itself, for the export (#24509).
  const findingsRuns = ref<Partial<Record<FindingsList, FindingsRunMeta>>>({})
  const recordRun = (list: FindingsList, raw: { source_id?: string; timestamp?: string }, found?: unknown, files?: unknown) => {
    findingsRuns.value = {
      ...findingsRuns.value,
      [list]: {
        source_id: raw.source_id,
        ran_at: raw.timestamp,
        found: typeof found === 'number' ? found : undefined,
        files_analyzed: typeof files === 'number' ? files : undefined,
      },
    }
  }
  // A failed run keeps what the earlier one said, so the export can name both.
  const recordFailure = (list: FindingsList) => {
    findingsRuns.value = { ...findingsRuns.value, [list]: { ...findingsRuns.value[list], failed: true } }
  }

  // #24631: one scanned file's findings take the place of that list's rows.
  const takeFileFindings = (list: FindingsList, rows: unknown[], raw: { timestamp?: string; total_findings?: number }, file: string) => {
    const lists = { security: securityFindingsEndpoint, performance: performanceFindingsEndpoint, redis: redisOptimizationsEndpoint }
    const target = lists[list] as unknown as { data: Ref<unknown>; reset: () => void }
    target.reset()
    target.data.value = rows
    recordRun(list, raw, raw.total_findings, 1)
    findingsRuns.value = { ...findingsRuns.value, [list]: { ...findingsRuns.value[list], file } }
  }

  const isFindingsRunFailed = (list: FindingsList) => !!findingsRuns.value[list]?.failed

  // #20491: the stored findings of a finished run take the place of that list's rows.
  // A failed live run stays said: its rows are replaced only into an empty list, or when asked by name.
  const takeStoredFindings = (list: FindingsList, raw: StoredFindings, force = false) => {
    const lists = { security: securityFindingsEndpoint, performance: performanceFindingsEndpoint, redis: redisOptimizationsEndpoint }
    const target = lists[list] as unknown as { data: Ref<unknown>; reset: () => void }
    const failed = isFindingsRunFailed(list)
    if (failed && !force && (target.data.value as unknown[] | null)?.length) return
    if (!failed) target.reset()
    target.data.value = findingRows(raw.status, list === 'redis' ? raw.optimizations : raw.findings)
    const found = list === 'redis' ? raw.summary?.total_optimizations : raw.total_findings
    recordRun(list, raw, found, raw.summary?.files_analyzed)
    if (failed) recordFailure(list)
  }

  /** The lists that hold one file's findings, and that file. */
  const findingsFileScopes = computed(() => {
    const scopes: Partial<Record<FindingsList, string>> = {}
    for (const list of ['security', 'performance', 'redis'] as const) {
      const file = findingsRuns.value[list]?.file
      if (file) scopes[list] = file
    }
    return scopes
  })

  const securityFindingsEndpoint = useFetchEndpoint<
    Schemas['SecurityAnalyzeResultResponse'],
    SecurityFindingDetail[]
  >({
    path: '/api/code-intelligence/security/analyze',
    method: 'POST',
    scopeToSource: true,
    requireSource: true,
    body: () => ({}),
    pickData: (r) => findingRows(r.status, r.findings),
    onSuccess: (_rows, r) => recordRun('security', r, r.total_findings, r.summary?.files_analyzed),
    onError: () => recordFailure('security'),
  }, { withSourceId })
  const showSecurityDetails = ref(false)

  const performanceFindingsEndpoint = useFetchEndpoint<
    Schemas['PerformanceAnalyzeResultResponse'],
    PerformanceFindingDetail[]
  >({
    path: '/api/code-intelligence/performance/analyze',
    method: 'POST',
    scopeToSource: true,
    requireSource: true,
    body: () => ({}),
    pickData: (r) => findingRows(r.status, r.findings),
    onSuccess: (_rows, r) => recordRun('performance', r, r.total_findings, r.summary?.files_analyzed),
    onError: () => recordFailure('performance'),
  }, { withSourceId })
  const showPerformanceDetails = ref(false)

  const redisOptimizationsEndpoint = useFetchEndpoint<
    Schemas['RedisAnalyzeResultResponse'],
    RedisOptimization[]
  >({
    path: '/api/code-intelligence/redis/analyze',
    method: 'POST',
    scopeToSource: true,
    requireSource: true,
    body: () => ({}),
    pickData: (r) => findingRows(r.status, r.optimizations),
    onSuccess: (_rows, r) => recordRun('redis', r, r.summary?.total_optimizations, r.summary?.files_analyzed),
    onError: () => recordFailure('redis'),
  }, { withSourceId })
  const showRedisDetails = ref(false)

  // Set once a live scan succeeds after a failed stored read; cleared by the next stored read.
  const cachedReadSuperseded = ref(false)

  const codeFindingsExport = computed(() =>
    buildFindingsExport(findingsRuns.value, {
      security: securityFindingsEndpoint.data.value,
      performance: performanceFindingsEndpoint.data.value,
      redis: redisOptimizationsEndpoint.data.value,
    }),
  )

  // --- Score loaders ---

  const loadSecurityScore = async () => {
    if (!sourceIdQuery.value.source_id) return
    const result = await _loadSecurityScoreTask(undefined, sourceIdQuery.value)
    // A successful live scan supersedes an earlier failed stored read.
    if (result && !liveSecurityScoreError.value) cachedReadSuperseded.value = true
  }

  const loadPerformanceScore = async () => {
    await performanceScoreEndpoint.load()
  }

  const loadRedisHealth = async () => {
    await redisHealthEndpoint.load()
  }

  // --- Detailed findings loaders; each answers whether the load succeeded ---

  const loadSecurityFindings = async () => {
    await securityFindingsEndpoint.load()
    return !securityFindingsEndpoint.error.value
  }

  const loadPerformanceFindings = async () => {
    await performanceFindingsEndpoint.load()
    return !performanceFindingsEndpoint.error.value
  }

  const loadRedisOptimizations = async () => {
    await redisOptimizationsEndpoint.load()
    return !redisOptimizationsEndpoint.error.value
  }

  // --- Toggle functions ---

  const toggleSecurityDetails = async () => {
    showSecurityDetails.value = !showSecurityDetails.value
    if (
      showSecurityDetails.value &&
      !securityFindingsEndpoint.data.value?.length
    ) {
      await loadSecurityFindings()
    }
  }

  const togglePerformanceDetails = async () => {
    showPerformanceDetails.value = !showPerformanceDetails.value
    if (
      showPerformanceDetails.value &&
      !performanceFindingsEndpoint.data.value?.length
    ) {
      await loadPerformanceFindings()
    }
  }

  const toggleRedisDetails = async () => {
    showRedisDetails.value = !showRedisDetails.value
    if (
      showRedisDetails.value &&
      !redisOptimizationsEndpoint.data.value?.length
    ) {
      await loadRedisOptimizations()
    }
  }

  // --- Cached security score loader (#5235: best-effort read; on failure
  // the useTaskLoader-backed `securityScore` ref is left untouched) ---

  // The read itself lives in useCachedSecurityScore (#18907). On no_data / error the
  // `securityScore` ref is left alone so a prior live-scan result remains visible.
  const cachedSecurityScoreEndpoint = useCachedSecurityScore({
    withSourceId,
    onSuccess: (picked) => {
      securityScore.value = picked
    },
  })

  // A failed stored read (422, network) shows in the panel's error slot; a legitimate
  // `no_data` leaves the endpoint error empty, so it stays the empty state.
  /** Why a kept score is not shown, as its stored read says (#20491). */
  const keptScoreProblem = () => {
    const reason = (cachedSecurityScoreEndpoint.raw.value as { reason?: string } | null)?.reason
    if (!reason) return ''
    return i18n.global.t(`analytics.codebase.lastResult.${reason === 'too_large' ? 'tooLarge' : 'unreadable'}`)
  }
  const securityScoreError = computed(
    () =>
      liveSecurityScoreError.value ||
      (!cachedReadSuperseded.value && keptScoreProblem()) ||
      (cachedSecurityScoreEndpoint.error.value && !cachedReadSuperseded.value
        ? i18n.global.t('analytics.codebase.errors.cachedSecurityScoreFailed', {
            error: cachedSecurityScoreEndpoint.error.value,
          })
        : ''),
  )

  // A new stored read starts afresh: it clears its own error, so its outcome is what shows.
  const loadCachedSecurityScore = async () => {
    cachedReadSuperseded.value = false
    await cachedSecurityScoreEndpoint.load()
    void followGoingRun(cachedSecurityScoreEndpoint.raw.value, _followSecurityScoreTask, loadCachedSecurityScore)
  }

  return {
    // Scores
    securityScore,
    // The stored read counts as loading too, so its refresh button spins (#24631).
    loadingSecurityScore: computed(() => loadingSecurityScore.value || cachedSecurityScoreEndpoint.loading.value),
    securityScoreError,
    securityScanFailed: computed(() => !!liveSecurityScoreError.value),
    performanceScore: performanceScoreEndpoint.data,
    loadingPerformanceScore: performanceScoreEndpoint.loading,
    performanceScoreError: performanceScoreEndpoint.error,
    redisHealth,
    loadingRedisHealth,
    redisHealthError,
    loadSecurityScore,
    loadPerformanceScore,
    loadRedisHealth,
    // Detailed findings
    securityFindings: securityFindingsEndpoint.data,
    loadingSecurityFindings: securityFindingsEndpoint.loading,
    securityFindingsError: securityFindingsEndpoint.error,
    performanceFindingsError: performanceFindingsEndpoint.error,
    redisOptimizationsError: redisOptimizationsEndpoint.error,
    takeFileFindings,
    takeStoredFindings,
    recordFileScanFailure: recordFailure,
    isFindingsRunFailed,
    findingsFileScopes,
    showSecurityDetails,
    performanceFindings: performanceFindingsEndpoint.data,
    loadingPerformanceFindings: performanceFindingsEndpoint.loading,
    showPerformanceDetails,
    redisOptimizations: redisOptimizationsEndpoint.data,
    loadingRedisOptimizations: redisOptimizationsEndpoint.loading,
    showRedisDetails,
    loadSecurityFindings,
    loadPerformanceFindings,
    loadRedisOptimizations,
    toggleSecurityDetails,
    togglePerformanceDetails,
    toggleRedisDetails,
    codeFindingsExport,
    // Cached
    loadCachedSecurityScore,
  }
}
