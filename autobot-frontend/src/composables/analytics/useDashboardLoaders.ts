// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useDashboardLoaders
 *
 * Encapsulates the dashboard overview panel data loaders for the
 * Enhanced Analytics Dashboard Cards section: system overview,
 * communication patterns, code quality, and performance metrics.
 *
 * Issue #1579: Extracted from CodebaseAnalytics.vue
 */

import { computed, ref, type Ref } from 'vue'
import { useFetchEndpoint } from '@/composables/api/useFetchEndpoint'
import { createLogger } from '@/utils/debugUtils'
import { buildCodeQuality } from './codeQualityOverview'
import { keptProblemText } from './resultTimes'
import { buildCommunicationPatterns, buildPerformanceMetrics, buildSystemOverview } from './dashboardFigures'
import type { CommunicationPatternsData, PerformanceMetricsData, SystemOverviewData } from './dashboardFigures'
import type { CodeQualityData } from './codeQualityOverview'

const logger = createLogger('useDashboardLoaders')

export type { CodeQualityData } from './codeQualityOverview'
export type { CommunicationPatternsData, PerformanceMetricsData, SystemOverviewData } from './dashboardFigures'

export interface UseDashboardLoadersDeps {
  /** Helper that appends ?source_id= to a URL. */
  withSourceId: (url: string) => string
  /** Additional refresh callbacks to run during refreshAllMetrics. */
  additionalRefreshCallbacks: () => Promise<void>[]
  /** What the 30 s live timer reads besides the overview cards. */
  liveReads?: () => Promise<unknown>[]
}

export function useDashboardLoaders(deps: UseDashboardLoadersDeps) {
  const systemOverview = ref<SystemOverviewData | null>(null)
  const communicationPatterns = ref<CommunicationPatternsData | null>(null)
  const codeQuality = ref<CodeQualityData | null>(null)
  const performanceMetrics = ref<PerformanceMetricsData | null>(null)
  const realTimeEnabled = ref(false)
  const refreshInterval = ref<ReturnType<typeof setInterval> | null>(null)

  // --- Endpoints (#5257) ---------------------------------------------------
  // All but `duplicatesEndpoint` are non-codebase (quality / debt /
  // performance / monitoring / communication). Default scopeToSource: false
  // applies. pickData returns the raw response so per-loader synthesis can
  // access nested fields (health_score, breakdown, patterns_enabled, etc.).

  type Raw = Record<string, unknown>

  const commPatternsEndpoint = useFetchEndpoint<Raw, Raw>({
    path: '/api/analytics/communication/patterns',
    pickData: (r) => r,
    label: 'Communication patterns',
  })

  const qualityHealthEndpoint = useFetchEndpoint<Raw, Raw>(
    {
      path: '/api/quality/health-score',
      scopeToSource: true,
      requireSource: true,
      pickData: (r) => r,
      label: 'Quality health score',
    },
    { withSourceId: deps.withSourceId },
  )

  const duplicatesEndpoint = useFetchEndpoint<Raw, Raw>(
    {
      path: '/api/analytics/codebase/duplicates/cached', // #20491: page open reads, never scans
      scopeToSource: true,
      requireSource: true,
      pickData: (r) => r,
      label: 'Codebase duplicates',
    },
    { withSourceId: deps.withSourceId },
  )

  const debtSummaryEndpoint = useFetchEndpoint<Raw, Raw>(
    {
      path: '/api/debt/summary',
      scopeToSource: true,
      requireSource: true, // #22198: the route answers 422 without `source_id`
      pickData: (r) => r,
      label: 'Technical debt summary',
    },
    { withSourceId: deps.withSourceId },
  )

  const performanceSummaryEndpoint = useFetchEndpoint<Raw, Raw>({
    path: '/api/performance/summary',
    pickData: (r) => r,
    label: 'Performance summary',
  })

  const monitoringStatusEndpoint = useFetchEndpoint<Raw, Raw>({
    path: '/api/monitoring/status',
    pickData: (r) => r,
    label: 'Monitoring status',
  })

  // #20491: a plain read of live metrics; the POST form queues a task on every page open.
  // One instance per card: a second load on a shared one would abort the first (#24631).
  const overviewRead = () =>
    useFetchEndpoint<Raw, Raw>({
      path: '/api/analytics/dashboard/overview',
      pickData: (r) => r,
      label: 'System overview',
    })
  const overviewEndpoint = overviewRead()
  const hostEndpoint = overviewRead()

  const qualityEndpoints = [qualityHealthEndpoint, duplicatesEndpoint, debtSummaryEndpoint]
  const performanceEndpoints = [performanceSummaryEndpoint, monitoringStatusEndpoint, hostEndpoint]
  const firstError = (endpoints: { error: Ref<string> }[]) =>
    computed(() => endpoints.map((e) => e.error.value).find(Boolean) ?? '')
  const anyLoading = (endpoints: { loading: Ref<boolean> }[]) =>
    computed(() => endpoints.some((e) => e.loading.value))

  // #24631: a failed load leaves what the card shows; its `...Error` says that it failed.
  const loadSystemOverview = async () => {
    await overviewEndpoint.load()
    if (overviewEndpoint.error.value || !overviewEndpoint.data.value) return
    systemOverview.value = buildSystemOverview(overviewEndpoint.data.value)
  }

  const loadCommunicationPatterns = async () => {
    await commPatternsEndpoint.load()
    if (commPatternsEndpoint.error.value) return
    const result = commPatternsEndpoint.data.value
    communicationPatterns.value = result ? buildCommunicationPatterns(result) : null
  }

  /** Why the kept quality score is not shown, as its read says (#20491). */
  const keptQualityProblem = ref('')
  const loadCodeQuality = async () => {
    await Promise.all(qualityEndpoints.map((e) => e.load()))
    const healthData = qualityHealthEndpoint.data.value
    const debtData = debtSummaryEndpoint.data.value
    // The endpoints keep their last data on failure, which may be another source's.
    const current = (e: (typeof qualityEndpoints)[number]) => (e.error.value ? null : e.data.value)

    // #24631: nothing answered, so the card keeps what it shows; the page remounts per source.
    if (qualityEndpoints.every((e) => e.error.value)) return
    const reason = current(qualityHealthEndpoint)?.reason
    keptQualityProblem.value = reason ? keptProblemText(reason) : ''
    if (healthData?.status === 'no_data' && debtData?.status === 'no_data') {
      codeQuality.value = null
      logger.debug('No code quality data - run indexing first')
      return
    }

    codeQuality.value = buildCodeQuality(
      current(qualityHealthEndpoint),
      current(duplicatesEndpoint),
      current(debtSummaryEndpoint),
    )
  }

  const loadPerformanceMetrics = async () => {
    await Promise.all(performanceEndpoints.map((e) => e.load()))
    if (performanceEndpoints.every((e) => e.error.value)) return
    const current = (e: (typeof performanceEndpoints)[number]) => (e.error.value ? null : e.data.value)
    performanceMetrics.value = buildPerformanceMetrics(
      current(performanceSummaryEndpoint),
      current(monitoringStatusEndpoint),
      current(hostEndpoint),
    )
  }

  // "Refresh All": the overview cards, and every stored read the page hands in (#20491).
  const refreshAllMetrics = async () => {
    await Promise.all([
      loadSystemOverview(),
      loadCommunicationPatterns(),
      loadCodeQuality(),
      loadPerformanceMetrics(),
      ...deps.additionalRefreshCallbacks(),
    ])
  }

  // #24631: the 30 s timer reads the live cards and statistics only, without a toast.
  const refreshLiveMetrics = async () => {
    await Promise.all([
      loadSystemOverview(),
      loadCommunicationPatterns(),
      loadCodeQuality(),
      loadPerformanceMetrics(),
      ...(deps.liveReads?.() ?? []),
    ])
  }

  const toggleRealTime = () => {
    if (realTimeEnabled.value) {
      refreshInterval.value = setInterval(refreshLiveMetrics, 30000)
    } else {
      if (refreshInterval.value) {
        clearInterval(refreshInterval.value)
        refreshInterval.value = null
      }
    }
  }

  return {
    // State
    systemOverview,
    communicationPatterns,
    codeQuality,
    performanceMetrics,
    realTimeEnabled,
    refreshInterval,
    systemOverviewError: firstError([overviewEndpoint]),
    communicationPatternsError: firstError([commPatternsEndpoint]),
    codeQualityError: computed(() => qualityEndpoints.map((e) => e.error.value).find(Boolean) || keptQualityProblem.value),
    performanceMetricsError: firstError(performanceEndpoints),
    systemOverviewLoading: anyLoading([overviewEndpoint]),
    communicationPatternsLoading: anyLoading([commPatternsEndpoint]),
    codeQualityLoading: anyLoading(qualityEndpoints),
    performanceMetricsLoading: anyLoading(performanceEndpoints),
    // Functions
    loadSystemOverview,
    loadCommunicationPatterns,
    loadCodeQuality,
    loadPerformanceMetrics,
    refreshAllMetrics,
    toggleRealTime,
  }
}
