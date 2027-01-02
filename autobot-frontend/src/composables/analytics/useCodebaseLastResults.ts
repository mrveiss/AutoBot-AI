// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useCodebaseLastResults (#20491)
 *
 * The list of Codebase Analytics sections that show their stored result, and where each goes.
 * Every mapping is the one the section's own loader uses.
 */

import { computed, provide, type Ref } from 'vue'
import { toCodeHealthScore } from '@/composables/useCodeIntelligence'
import type { useCodeIntelAnalysis } from './useCodeIntelAnalysis'
import { toApiEndpointAnalysis } from './useApiEndpointAnalysis'
import { toConfigDuplicates } from './useConfigDuplicates'
import { toEnvironmentAnalysis } from './useEnvironmentAnalysis'
import { toOwnershipAnalysis } from './useOwnershipAnalysis'
import { toPerformanceScore, toRedisHealth } from './useCodeIntelScores'
import { useLastResults, type LastResultEntry } from './useLastResults'
import { RESULT_TIMES_KEY, type AnalysisSection, type ResultKey } from './resultTimes'

/** Sections that get their stored result elsewhere, each with where. */
export const READ_ELSEWHERE = {
  dependencies: 'its cached route (useAnalyticsDataFetchers)',
  import_tree: 'its cached route (useAnalyticsDataFetchers)',
  duplicates: 'its cached route (useAnalyticsDataFetchers)',
  security_score: 'its cached route (useCachedSecurityScore)',
  bug_prediction: 'its cached route (useBugPrediction)',
  pattern_summary: 'the kept full run, read by the pattern panel (usePatternAnalysis)',
  quality_score: "the Code Quality card's health score route, which answers with it (useDashboardLoaders)",
} as const satisfies Partial<Record<AnalysisSection, string>>

const FINDINGS_SECTIONS: AnalysisSection[] = ['security_findings', 'performance_findings', 'redis_findings']

export interface CodebaseLastResultsDeps {
  sourceId: () => string
  intel: ReturnType<typeof useCodeIntelAnalysis>
  callGraph: {
    data: Ref<unknown>
    summary: Ref<unknown>
    orphaned: Ref<unknown>
    loading: Ref<boolean>
  }
}

type FindingsIntelList = 'security' | 'performance' | 'redis'

function entry<R, T>(section: AnalysisSection, data: Ref<T>, loading: Ref<boolean>, map: (raw: R) => T | null): LastResultEntry {
  return {
    section,
    current: () => data.value,
    busy: () => loading.value,
    apply: (result) => {
      const next = map(result as R)
      if (next !== null) data.value = next
    },
  }
}

function scoreEntries({ intel }: CodebaseLastResultsDeps): LastResultEntry[] {
  const health = intel.codeIntelHealthScore as Ref<unknown>
  return [
    entry('performance_score', intel.performanceScore, intel.loadingPerformanceScore, toPerformanceScore),
    entry('redis_health_score', intel.redisHealth, intel.loadingRedisHealth, toRedisHealth),
    entry('health_score', health, intel.codeIntelHealthScoreLoading, toCodeHealthScore),
  ]
}

function findingsEntries({ intel }: CodebaseLastResultsDeps): LastResultEntry[] {
  type Stored = Parameters<typeof intel.takeStoredFindings>[1]
  const of = (list: FindingsIntelList, data: Ref<unknown>, loading: Ref<boolean>): LastResultEntry => ({
    section: `${list}_findings`,
    current: () => data.value,
    busy: () => loading.value || intel.codeIntelLoading.value || intel.fileScanRunning.value,
    apply: (result, force) => intel.takeStoredFindings(list, result as unknown as Stored, force),
  })
  return [
    of('security', intel.securityFindings, intel.loadingSecurityFindings),
    of('performance', intel.performanceFindings, intel.loadingPerformanceFindings),
    of('redis', intel.redisOptimizations, intel.loadingRedisOptimizations),
  ]
}

function analysisEntries({ intel, callGraph }: CodebaseLastResultsDeps): LastResultEntry[] {
  const environment = entry('environment', intel.environmentAnalysis, intel.loadingEnvAnalysis, toEnvironmentAnalysis)
  return [
    entry('api_endpoints', intel.apiEndpointAnalysis, intel.loadingApiEndpoints, toApiEndpointAnalysis),
    entry('config_duplicates', intel.configDuplicatesAnalysis, intel.loadingConfigDuplicates, toConfigDuplicates),
    {
      ...environment,
      apply: (result) => {
        environment.apply(result)
        intel.llmFilteringResult.value = (result.llm_filtering ?? null) as typeof intel.llmFilteringResult.value
      },
    },
    entry('ownership', intel.ownershipAnalysis, intel.loadingOwnership, toOwnershipAnalysis),
    {
      section: 'call_graph',
      current: () => callGraph.data.value,
      beside: () => callGraph.orphaned.value,
      busy: () => callGraph.loading.value,
      apply: (result) => {
        if (!result.call_graph) return
        callGraph.data.value = result.call_graph
        callGraph.summary.value = result.summary ?? null
        callGraph.orphaned.value = result.orphaned_functions ?? []
      },
    },
  ]
}

export const lastResultEntries = (deps: CodebaseLastResultsDeps): LastResultEntry[] => [
  ...scoreEntries(deps),
  ...findingsEntries(deps),
  ...analysisEntries(deps),
]

export function useCodebaseLastResults(deps: CodebaseLastResultsDeps) {
  const results = useLastResults(lastResultEntries(deps), deps.sourceId)
  provide(RESULT_TIMES_KEY, (key: ResultKey) => results.time(key as AnalysisSection))
  return {
    loadLastResults: () => results.load(),
    rereadFindings: () => results.load(FINDINGS_SECTIONS, true),
    rereadingFindings: computed(() => results.isReading(FINDINGS_SECTIONS)),
  }
}
