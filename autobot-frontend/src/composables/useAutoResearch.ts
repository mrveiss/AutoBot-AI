// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { ref, type Ref } from 'vue'
import { isHttpError } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import { extractApiErrorMessage } from '@/utils/errorExtract'
import { showSubtleErrorNotification } from '@/utils/cacheManagement'
import { getApiBase } from '@/config/ssot-config'
import { usePollingJob } from '@/composables/usePollingJob'
import { useLoadingState } from '@/composables/useLoadingState'
import i18n from '@/i18n'
import type { components } from '@/types/generated/api'
import type { RiskTier } from '@/types/riskTier'

const logger = createLogger('useAutoResearch')

// --- Types ---

export interface ExperimentResult {
  val_bpb: number | null
  train_loss: number | null
  val_loss: number | null
  steps_completed: number
  tokens_per_second: number | null
  wall_time_seconds: number
  error_message: string | null
}

export interface Experiment {
  id: string
  hypothesis: string
  description: string
  state: string
  hyperparams: Record<string, unknown>
  result: ExperimentResult | null
  baseline_val_bpb: number | null
  tags: string[]
  created_at: number
  started_at: number | null
  completed_at: number | null
}

export interface ExperimentStats {
  total_experiments: number
  completed: number
  failed: number
  kept: number
  discarded: number
  best_val_bpb: number | null
  baseline_val_bpb: number | null
  avg_wall_time: number
  total_wall_time: number
  improvement_trend: number[]
}

export interface PromptVariant {
  id: string
  prompt_text: string
  output: string
  scores: Record<string, number>
  final_score: number
  round_number: number
  created_at: number
}

export interface OptimizationSession {
  id: string
  status: string
  rounds_completed: number
  max_rounds: number
  best_variant: PromptVariant | null
  baseline_score: number
  all_variants: PromptVariant[]
}

export interface ApprovalMetrics {
  baseline_val_bpb?: number | null
  result_val_bpb?: number | null
  improvement?: number | null
  improvement_pct?: number | null
}

/** A pending `autoresearch` row of the approval record, as the experiment views need it (#13421). */
export interface ApprovalRequest {
  id: string
  session_id: string
  experiment_id: string
  risk_tier?: RiskTier
  metrics?: ApprovalMetrics
}

type ApprovalRow = components['schemas']['ApprovalGateResponse']

function toApprovalRequest(row: ApprovalRow): ApprovalRequest {
  const context = (row.context ?? {}) as {
    session_id?: string
    experiment_id?: string
    details?: { metrics?: ApprovalMetrics }
  }
  return {
    id: row.id,
    session_id: context.session_id ?? '',
    experiment_id: context.experiment_id ?? '',
    risk_tier: row.risk_tier ?? undefined,
    metrics: context.details?.metrics,
  }
}

export interface ExperimentInsight {
  id: string
  statement: string
  confidence: number
  supporting_experiments: string[]
  related_hyperparams: string[]
  synthesized_at: number
  session_id: string | null
}

interface ExperimentsResponse {
  experiments?: Experiment[]
}

interface OptimizerStatusResponse {
  session?: OptimizationSession | null
}

interface VariantsResponse {
  variants?: PromptVariant[]
}

interface InsightsResponse {
  insights?: ExperimentInsight[]
}

// --- Composable ---

export function useAutoResearch() {
  const api = useApiClient()

  const experiments: Ref<Experiment[]> = ref([])
  const stats: Ref<ExperimentStats | null> = ref(null)
  const { isLoading: loading, wrap } = useLoadingState()
  const error: Ref<string | null> = ref(null)

  const optimizerStatus: Ref<OptimizationSession | null> = ref(null)
  const variants: Ref<PromptVariant[]> = ref([])

  const pendingApprovals: Ref<ApprovalRequest[]> = ref([])

  const decidingApprovals: Ref<ReadonlySet<string>> = ref(new Set<string>())

  const insights: Ref<ExperimentInsight[]> = ref([])

  // --- Experiments ---

  async function fetchExperiments(params?: {
    limit?: number
    offset?: number
    state?: string
  }): Promise<void> {
    error.value = null
    await wrap(async () => {
      try {
        const query = new URLSearchParams()
        if (params?.limit != null) query.set('limit', String(params.limit))
        if (params?.offset != null) query.set('offset', String(params.offset))
        if (params?.state) query.set('state', params.state)
        const response = await api.get<ExperimentsResponse>(`${getApiBase()}/autoresearch/experiments?${query}`)
        experiments.value = response.experiments ?? []
      } catch (err) {
        const msg = extractApiErrorMessage(err, i18n.global.t('autoResearch.errors.fetchExperiments'))
        logger.error('fetchExperiments failed:', err)
        error.value = msg
        showSubtleErrorNotification('AutoResearch', msg, 'warning')
      }
    })
  }

  async function fetchStats(): Promise<void> {
    try {
      const response = await api.get<ExperimentStats>(`${getApiBase()}/autoresearch/experiments/stats`)
      stats.value = response
    } catch (err) {
      const msg = extractApiErrorMessage(err, i18n.global.t('autoResearch.errors.fetchExperimentStats'))
      logger.error('fetchStats failed:', err)
      error.value = msg
      showSubtleErrorNotification('AutoResearch', msg, 'warning')
    }
  }

  // --- Prompt Optimizer ---

  async function fetchOptimizerStatus(): Promise<void> {
    try {
      const response = await api.get<OptimizerStatusResponse>(`${getApiBase()}/autoresearch/prompt-optimizer/status`)
      optimizerStatus.value = response.session ?? null
    } catch (err) {
      const msg = extractApiErrorMessage(err, i18n.global.t('autoResearch.errors.fetchOptimizerStatus'))
      logger.error('fetchOptimizerStatus failed:', err)
      error.value = msg
      showSubtleErrorNotification('AutoResearch', msg, 'warning')
    }
  }

  async function startOptimization(
    agentName: string,
    maxRounds: number = 3,
  ): Promise<void> {
    await api.post<unknown>(`${getApiBase()}/autoresearch/prompt-optimizer/start`, {
      agent_name: agentName,
      max_rounds: maxRounds,
    })
    await fetchOptimizerStatus()
  }

  async function cancelOptimization(): Promise<void> {
    await api.post<unknown>(`${getApiBase()}/autoresearch/prompt-optimizer/cancel`)
    await fetchOptimizerStatus()
  }

  async function fetchVariants(sessionId: string): Promise<void> {
    const response = await api.get<VariantsResponse>(
      `${getApiBase()}/autoresearch/prompt-optimizer/variants/${sessionId}`,
    )
    variants.value = response.variants ?? []
  }

  async function scoreVariant(
    variantId: string,
    sessionId: string,
    score: number,
    comment: string = '',
  ): Promise<void> {
    await api.post<unknown>(
      `${getApiBase()}/autoresearch/prompt-optimizer/variants/${variantId}/score?session_id=${sessionId}`,
      { score, comment },
    )
  }

  // --- Approvals ---

  let approvalReads = 0
  let appliedApprovalRead = 0

  /** An answer older than one already shown is dropped, so a slow poll cannot bring back a decided card. */
  async function fetchPendingApprovals(): Promise<void> {
    const read = ++approvalReads
    const rows = await api.get<ApprovalRow[]>(`${getApiBase()}/approval-gates/pending?source=autoresearch`)
    if (read < appliedApprovalRead) return
    appliedApprovalRead = read
    pendingApprovals.value = rows.map(toApprovalRequest)
  }

  /** What a refused decision says: closed (expired or decided), not allowed, or not recorded. */
  function refusalText(err: unknown): string {
    const status = isHttpError(err) ? err.status : 0
    if (status === 403) return i18n.global.t('autoResearch.errors.decisionRefused')
    if (status === 400 || status === 404 || status === 409) return i18n.global.t('autoResearch.errors.decisionClosed')
    return i18n.global.t('autoResearch.errors.decisionFailed')
  }

  /** The list is read again even when the decision is refused, and the card can be used again. */
  async function decide(approvalId: string, verb: 'approve' | 'reject'): Promise<void> {
    if (decidingApprovals.value.has(approvalId)) return
    decidingApprovals.value = new Set(decidingApprovals.value).add(approvalId)
    try {
      // Each address is a literal: the contract test checks it against the served routes.
      if (verb === 'approve') await api.post<unknown>(`${getApiBase()}/approval-gates/${approvalId}/approve`, {})
      else await api.post<unknown>(`${getApiBase()}/approval-gates/${approvalId}/reject`, {})
    } catch (err) {
      logger.error('Approval decision failed:', err)
      showSubtleErrorNotification('AutoResearch', refusalText(err), 'warning')
    }
    try {
      await fetchPendingApprovals()
    } catch (err) {
      logger.error('fetchPendingApprovals failed:', err)
    } finally {
      const next = new Set(decidingApprovals.value)
      next.delete(approvalId)
      decidingApprovals.value = next
    }
  }

  const approveExperiment = (approvalId: string): Promise<void> => decide(approvalId, 'approve')
  const rejectExperiment = (approvalId: string): Promise<void> => decide(approvalId, 'reject')

  // --- Insights ---

  async function fetchInsights(minConfidence: number = 0): Promise<void> {
    const response = await api.get<InsightsResponse>(
      `${getApiBase()}/autoresearch/insights?min_confidence=${minConfidence}`,
    )
    insights.value = response.insights ?? []
  }

  async function searchInsights(query: string): Promise<void> {
    const response = await api.get<InsightsResponse>(
      `${getApiBase()}/autoresearch/insights/search?q=${encodeURIComponent(query)}`,
    )
    insights.value = response.insights ?? []
  }

  // --- Polling ---

  let _stopAutoResearchPoller: (() => void) | null = null

  function startPolling(intervalMs: number = 10000): void {
    if (_stopAutoResearchPoller) _stopAutoResearchPoller()
    const poller = usePollingJob<void>(
      async () => {
        await Promise.all([
          fetchExperiments(),
          fetchStats(),
          fetchOptimizerStatus(),
          fetchPendingApprovals(),
        ])
      },
      { intervalMs }
    )
    _stopAutoResearchPoller = poller.stop
    poller.start('')
  }

  function stopPolling(): void {
    if (_stopAutoResearchPoller) _stopAutoResearchPoller()
    _stopAutoResearchPoller = null
  }

  return {
    experiments,
    stats,
    loading,
    error,
    fetchExperiments,
    fetchStats,
    optimizerStatus,
    startOptimization,
    cancelOptimization,
    variants,
    fetchVariants,
    scoreVariant,
    pendingApprovals,
    decidingApprovals,
    fetchPendingApprovals,
    approveExperiment,
    rejectExperiment,
    insights,
    fetchInsights,
    searchInsights,
    startPolling,
    stopPolling,
  }
}
