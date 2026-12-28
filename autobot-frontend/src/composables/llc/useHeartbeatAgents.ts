// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The agents of one company and the runs of the agent that is open, as the heartbeat monitor shows them.
// A failed load is its own state (#12707): "no agents" and "no runs" are answers of the server, never a guess.
import { ref, type Ref } from 'vue'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useHeartbeatAgents')

export interface HeartbeatAgent {
  id: string
  name: string
  adapter_type?: string
  heartbeat_enabled: boolean
  last_heartbeat_at?: string
  last_run_status?: string
  current_run_started_at?: string
}

export interface AgentRun {
  id: string
  status: string
  /** Skip reason for SKIPPED runs, failure text for FAILED ones (#12681). */
  error?: string | null
  started_at: string
  finished_at?: string
  completed_at?: string
  context_snapshot?: Record<string, unknown>
}

const rowsOf = <T>(data: T[] | { items: T[] }): T[] => (Array.isArray(data) ? data : (data.items ?? []))

export function useHeartbeatAgents(companyId: Readonly<Ref<string>>) {
  const api = useApiClient()
  const agents = ref<HeartbeatAgent[]>([])
  const isLoading = ref(false)
  const loadFailed = ref(false)
  const runHistory = ref<AgentRun[]>([])
  const historyLoading = ref(false)
  const historyFailed = ref(false)
  let latestHistory = 0

  /** A failed refresh keeps the rows of the last good answer on screen, next to the message. */
  async function fetchAgents(): Promise<void> {
    isLoading.value = true
    try {
      // The backend takes the caller's own organization when company_id is left out.
      agents.value = rowsOf(
        await api.get<HeartbeatAgent[] | { items: HeartbeatAgent[] }>(`/api/llc/agents?company_id=${companyId.value}`),
      )
      loadFailed.value = false
    } catch (err) {
      logger.error('Failed to fetch agents', err)
      loadFailed.value = true
    } finally {
      isLoading.value = false
    }
  }

  /** Only the agent asked for last may fill the list: a slow answer must not show another agent's runs. */
  async function fetchRuns(agentId: string): Promise<void> {
    const request = ++latestHistory
    historyLoading.value = true
    historyFailed.value = false
    runHistory.value = []
    try {
      const data = await api.get<AgentRun[] | { items: AgentRun[] }>(`/api/llc/agents/${agentId}/runs`)
      if (request === latestHistory) runHistory.value = rowsOf(data)
    } catch (err) {
      logger.error('Failed to fetch run history', err)
      if (request === latestHistory) historyFailed.value = true
    } finally {
      if (request === latestHistory) historyLoading.value = false
    }
  }

  return { agents, isLoading, loadFailed, fetchAgents, runHistory, historyLoading, historyFailed, fetchRuns }
}
