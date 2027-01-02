// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useEnvironmentAnalysis
 *
 * Environment variable scanning with optional AI-powered filtering.
 * Extracted from useSpecializedAnalysis (Issue #2372).
 *
 * Migrated from raw fetchWithAuth to useFetchEndpoint (#6022) for
 * AbortController, race protection, and consistent error handling.
 */

import { computed, ref } from 'vue'
import { useFetchEndpoint } from '@/composables/api/useFetchEndpoint'
import { createLogger } from '@/utils/debugUtils'
import type {
  AiFilteringModelState,
  UseCodeIntelAnalysisDeps,
  EnvironmentAnalysisResult,
} from './codeIntelTypes'

const logger = createLogger('useEnvironmentAnalysis')

interface EnvAnalysisRaw {
  status: string
  total_hardcoded_values?: number
  message?: string
  high_priority_count?: number
  recommendations_count?: number
  categories?: Record<string, number>
  analysis_time_seconds?: number
  hardcoded_values?: unknown[]
  recommendations?: unknown[]
  llm_filtering?: {
    enabled: boolean
    model: string
    original_count: number
    filtered_count: number
    reduction_percent: number
    filter_priority: string | null
  }
}

/** The result inside an answer of the route; the stored answer has the same shape (#20491). */
export function toEnvironmentAnalysis(raw: EnvAnalysisRaw): EnvironmentAnalysisResult | null {
  if (raw.status === 'no_data') {
    logger.debug('No environment analysis data - run indexing first')
    return null
  }
  // #17629: a failed or timed-out analysis is an error to show, not "no data".
  if (raw.status === 'error' || raw.status === 'partial') {
    throw new Error(raw.message || `Environment analysis ${raw.status}`)
  }
  if (raw.status !== 'success') return null
  return {
    total_hardcoded_values: raw.total_hardcoded_values ?? 0,
    high_priority_count: raw.high_priority_count ?? 0,
    recommendations_count: raw.recommendations_count ?? 0,
    categories: raw.categories ?? {},
    analysis_time_seconds: raw.analysis_time_seconds ?? 0,
    hardcoded_values: (raw.hardcoded_values ?? []) as EnvironmentAnalysisResult['hardcoded_values'],
    recommendations: (raw.recommendations ?? []) as EnvironmentAnalysisResult['recommendations'],
  }
}

export function useEnvironmentAnalysis(
  deps: UseCodeIntelAnalysisDeps,
) {
  const { rootPath, withSourceId } = deps

  const useAiFiltering = ref(false)
  // #15502: the frontend holds no model literal; the backend names the filter model.
  const aiFilteringModel = ref<string | null>(null)
  // True once the default-model fetch failed or returned none, so the hint
  // stops saying "loading" and names the server default instead (#15502).
  const aiFilteringModelUnavailable = ref(false)
  const aiFilteringModelState = computed<AiFilteringModelState>(() => ({
    model: aiFilteringModel.value,
    unavailable: aiFilteringModelUnavailable.value,
  }))
  const aiFilteringPriority = ref('high')
  const llmFilteringResult = ref<{
    enabled: boolean
    model: string
    original_count: number
    filtered_count: number
    reduction_percent: number
    filter_priority: string | null
  } | null>(null)

  const endpoint = useFetchEndpoint<EnvAnalysisRaw, EnvironmentAnalysisResult>(
    {
      path: '/api/analytics/codebase/env-analysis',
      scopeToSource: true,
      requireSource: true,
      pickData: toEnvironmentAnalysis,
      // #17629: a refusal names its reason in the body (503: the analyzer is not available).
      onResponse: async (response) => {
        const body = (await response.json().catch(() => null)) as EnvAnalysisRaw | null
        return body?.message
      },
      onSuccess: (_data, raw) => {
        if (raw.llm_filtering) {
          llmFilteringResult.value = raw.llm_filtering
          logger.info('LLM filtering applied:', raw.llm_filtering)
        }
      },
      onError: (message, err) => {
        logger.error('Failed to load environment analysis:', err)
        // error surface is handled by endpoint.error
      },
      label: 'Environment analysis',
    },
    { withSourceId },
  )

  const defaultModelEndpoint = useFetchEndpoint<{ model: string }, string>({
    path: '/api/analytics/codebase/env-analysis/default-model',
    pickData: (raw) => raw.model || null,
    onSuccess: (model) => {
      aiFilteringModel.value = model
    },
    onNoData: () => {
      aiFilteringModelUnavailable.value = true
    },
    onError: (_message, err) => {
      aiFilteringModelUnavailable.value = true
      logger.error('Failed to load the AI filtering default model:', err)
    },
    label: 'Environment analysis default model',
  })
  void defaultModelEndpoint.load()

  const loadEnvironmentAnalysis = async () => {
    if (!rootPath.value) return
    llmFilteringResult.value = null

    const queryExtras: Record<string, string> = {
      path: rootPath.value,
      refresh: 'true', // #24631: ask for a current answer, not the server's cached one
    }
    if (useAiFiltering.value) {
      queryExtras['use_llm_filter'] = 'true'
      if (aiFilteringModel.value) {
        queryExtras['llm_model'] = aiFilteringModel.value
      }
      queryExtras['filter_priority'] = aiFilteringPriority.value
    }

    return endpoint.loadOutcome(queryExtras)
  }

  return {
    environmentAnalysis: endpoint.data,
    loadingEnvAnalysis: endpoint.loading,
    envAnalysisError: endpoint.error,
    useAiFiltering,
    aiFilteringModel,
    aiFilteringModelUnavailable,
    aiFilteringModelState,
    aiFilteringPriority,
    llmFilteringResult,
    loadEnvironmentAnalysis,
    canRunEnvironmentAnalysis: computed(() => Boolean(rootPath.value && deps.sourceIdQuery.value.source_id)),
  }
}
