// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0

/**
 * What the cost dashboard loads: agent budgets, cost events and the step rollup. Each request that
 * did not answer is reported as failed, so the view never shows it as "no spend" (#12707).
 */
import { reactive, ref, type Ref } from 'vue'
import { useLatestRequest } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import type { components } from '@/types/generated/api'

const logger = createLogger('CostDashboard')

type RollupBucket = components['schemas']['RollupBucketOut']

export interface BudgetEntry {
  agent_id: string
  agent_name?: string
  budget_mode: 'dollars' | 'tokens'
  budget_limit: string
  budget_spent: string
  token_limit: number | null
  tokens_spent: number
  remaining: string
  is_over_limit: boolean
  alert_triggered: boolean
  alert_threshold: number
}

/**
 * A row from `/api/llc/cost-events` (#13617).
 *
 * Nullable where the server genuinely has nothing to send: today these rows
 * are per-agent budget *totals*, not a per-event log, so there is no date, no
 * single model, and no input/output split. Declaring those non-null is what
 * let the view read `undefined` off every field and crash on the first row.
 */
export interface CostEvent {
  id: string
  agent_id: string
  work_item_id?: string | null
  model?: string | null
  provider?: string | null
  input_tokens?: number | null
  output_tokens?: number | null
  /** Total tokens against the budget, when the in/out split is unknown. */
  tokens_spent?: number | null
  cost: number
  created_at?: string | null
  /** What this row is — `budget_summary` means a running total, not an event. */
  source?: string | null
}

export function useCostDashboardData(companyId: Readonly<Ref<string>>) {
  const api = useApiClient()

  const budgets = ref<BudgetEntry[]>([])
  const costEvents = ref<CostEvent[]>([])
  const isLoading = ref(false)
  const costEventsUnavailable = ref(false)
  const failed = reactive({ budgets: false, events: false })

  /**
   * What the mapped operation costs to run, by role and by tool (#14599).
   *
   * Every bucket reports its coverage next to its total. A step nobody measured
   * is excluded from the sum and counted in `not_costable` — never folded in as
   * zero, which would make a partial total indistinguishable from a complete one.
   */
  const rollupByRole = ref<RollupBucket[]>([])
  const rollupByTool = ref<RollupBucket[]>([])
  /** Labour, tools and total (#14847); null until an answer carries all three. */
  const rollupTotals = ref<components['schemas']['OperationTotalsOut'] | null>(null)
  /** Only the newest rollup request may land: Retry can overtake a slow first load. */
  const rollupLatest = useLatestRequest()
  const rollupLoading = ref(false)
  /** The request did not answer — distinct from answering "nothing is mapped". */
  const rollupFailed = ref(false)

  async function fetchBudgets() {
    if (!companyId.value) return
    try {
      const data = await api.get<BudgetEntry[] | { items: BudgetEntry[] }>(`/api/llc/budget?company_id=${companyId.value}`)
      budgets.value = Array.isArray(data) ? data : (data as { items: BudgetEntry[] }).items ?? []
      failed.budgets = false
    } catch (err) {
      logger.warn('Budget fetch failed', err)
      failed.budgets = true
    }
  }

  async function fetchStepRollup() {
    if (!companyId.value) return
    rollupFailed.value = false
    rollupLoading.value = true
    const mine = rollupLatest.begin()
    try {
      const data = await api.get<components['schemas']['StepRollupResponse']>(
        `/api/llc/costs/step-rollup?company_id=${companyId.value}`,
      )
      if (!rollupLatest.isCurrent(mine)) return
      // Validated before it is rendered: a payload of the wrong shape reaching
      // the template is what took the whole role detail down in #14598, and the
      // dashboard down in #13617.
      rollupByRole.value = Array.isArray(data?.by_role) ? data.by_role : []
      rollupByTool.value = Array.isArray(data?.by_tool) ? data.by_tool : []
      const totals = data?.totals
      rollupTotals.value = totals?.labour && totals.tools && totals.total ? totals : null
    } catch (err) {
      if (!rollupLatest.isCurrent(mine)) return
      logger.error('Step rollup fetch failed', err)
      rollupByRole.value = []
      rollupByTool.value = []
      rollupTotals.value = null
      rollupFailed.value = true
    } finally {
      if (rollupLatest.isCurrent(mine)) rollupLoading.value = false
    }
  }

  async function fetchCostEvents() {
    if (!companyId.value) return
    isLoading.value = true
    try {
      const data = await api.get<CostEvent[] | { items: CostEvent[] }>(`/api/llc/cost-events?company_id=${companyId.value}`)
      costEvents.value = Array.isArray(data) ? data : (data as { items: CostEvent[] }).items ?? []
      costEventsUnavailable.value = false
      failed.events = false
    } catch (err: unknown) {
      const status = (err as { status?: number })?.status
      if (status === 404) {
        costEventsUnavailable.value = true
        failed.events = false
      } else {
        logger.error('Cost events fetch failed', err)
        failed.events = true
      }
    } finally {
      isLoading.value = false
    }
  }

  async function loadAll() {
    if (!companyId.value) return
    await Promise.all([fetchBudgets(), fetchCostEvents(), fetchStepRollup()])
  }

  return {
    budgets, costEvents, rollupByRole, rollupByTool, rollupTotals, rollupFailed, rollupLoading,
    isLoading, costEventsUnavailable, failed, fetchBudgets, fetchStepRollup, loadAll,
  }
}
