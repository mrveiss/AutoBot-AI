// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useAgentActivityData
 *
 * Encapsulates all backend fetch logic for the AgentActivityVisualization
 * component (#6079).
 *
 * Responsibilities:
 *  - Fetch `/agents/status` via fetchWithAuth → populate `agents`
 *  - Fetch `/analytics/agents/tasks/recent` via fetchWithAuth → populate `recentEvents`
 *  - Say why the agents could not be read (`failure`), and try again with growing pauses when that can pass
 *  - Expose `agents`, `recentEvents`, `fetchAgents`, `fetchEvents`, `refresh` and `poll`
 *    so the component owns zero fetching logic
 */

import { getCurrentScope, onScopeDispose, ref } from 'vue'
import { backoffDelay, isHttpError, RequestTimeoutError } from '@autobot/ui'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { getApiBase } from '@/config/ssot-config'
import { readStoredAuthToken } from '@/utils/authToken'
import { forgetRejectedSession } from '@/utils/rejectedSession'
import type { components } from '@/types/generated/api'

const logger = createLogger('useAgentActivityData')

// The wire shape of GET /agents/status, from the backend schema (#17514).
type AgentStatusListResponse = components['schemas']['AgentStatusListResponse']
type AgentStatusItem = components['schemas']['AgentStatusItem']

/** The schema types `type`/`status` and the task lists loosely; ActivityAgent narrows them to what the widget renders. */
function toAgent(item: AgentStatusItem): ActivityAgent {
  return {
    ...item,
    type: item.type as ActivityAgent['type'],
    status: (item.status ?? null) as ActivityAgent['status'],
    tasksCompleted: item.tasksCompleted ?? null,
    uptime: item.uptime ?? null,
    successRate: item.successRate ?? null,
    // #21270: null = the history was not readable; [] = measured, nothing happened.
    recentTasks: (item.recentTasks ?? null) as ActivityAgent['recentTasks'],
    activityTimeline: (item.activityTimeline ?? null) as ActivityAgent['activityTimeline'],
    activityWindowStart: item.activityWindowStart ?? null,
  }
}

// ── Shared Types ─────────────────────────────────────────────────────────────

export interface ActivityAgent {
  id: string
  name: string
  type: 'orchestrator' | 'worker' | 'monitor' | 'analyzer' | 'executor'
  // #9724: 'abstained' added — AgentActivityVisualization renders this state.
  // #17514: null = not reported. The server sends null for anything it does not measure,
  // never a 0 that reads as observed; the widget shows "not reported".
  status: 'working' | 'idle' | 'error' | 'paused' | 'abstained' | null
  companyId?: string | null
  companyName?: string | null
  currentTask?: string | null
  tasksCompleted: number | null
  uptime: number | null
  successRate: number | null
  // #21270: null = not reported (feed unreadable); [] = measured, none.
  recentTasks: Array<{
    id: string
    name: string
    status: 'completed' | 'failed' | 'cancelled'
    completedAt: number
  }> | null
  activityTimeline: Array<{
    task: string
    type: 'working' | 'idle' | 'error'
    startPercent: number
    widthPercent: number
    duration: number
  }> | null
  // #21270: UTC ms the timeline axis starts at; the widget labels its columns from it.
  activityWindowStart?: number | null
}

export interface ActivityEvent {
  id: string
  agentId: string
  agentName: string
  type: 'task_started' | 'task_completed' | 'task_failed' | 'agent_idle' | 'agent_error'
  message: string
  timestamp: number
}

// ── Sample-data helpers ───────────────────────────────────────────────────────
// Exported for Storybook/tests/previews. NOTE (BUG1): these are no longer used
// as a silent runtime fallback — when the API is unavailable the composable now
// surfaces an error state so the UI shows an empty/error message instead of
// presenting fabricated data as if it were real.

export function getSampleAgents(): ActivityAgent[] {
  const now = Date.now()
  return [
    {
      id: 'orch-1',
      name: 'Main Orchestrator',
      type: 'orchestrator',
      status: 'working',
      currentTask: 'Coordinating workflow execution',
      tasksCompleted: 142,
      uptime: 28800,
      successRate: 98,
      recentTasks: [
        { id: 't1', name: 'Workflow #456', status: 'completed', completedAt: now - 60000 },
        { id: 't2', name: 'Workflow #455', status: 'completed', completedAt: now - 300000 },
        { id: 't3', name: 'Workflow #454', status: 'failed', completedAt: now - 600000 }
      ],
      activityTimeline: [
        { task: 'Workflow coordination', type: 'working', startPercent: 0, widthPercent: 30, duration: 108000 },
        { task: 'Idle', type: 'idle', startPercent: 30, widthPercent: 10, duration: 36000 },
        { task: 'Task distribution', type: 'working', startPercent: 40, widthPercent: 60, duration: 216000 }
      ]
    },
    {
      id: 'worker-1',
      name: 'Code Analyzer',
      type: 'analyzer',
      status: 'working',
      currentTask: 'Analyzing backend/api/monitoring.py',
      tasksCompleted: 89,
      uptime: 14400,
      successRate: 95,
      recentTasks: [
        { id: 't4', name: 'Analyze config.py', status: 'completed', completedAt: now - 120000 },
        { id: 't5', name: 'Analyze utils.py', status: 'completed', completedAt: now - 480000 }
      ],
      activityTimeline: [
        { task: 'Code analysis', type: 'working', startPercent: 0, widthPercent: 45, duration: 162000 },
        { task: 'Reporting', type: 'working', startPercent: 50, widthPercent: 50, duration: 180000 }
      ]
    },
    {
      id: 'worker-2',
      name: 'Task Executor',
      type: 'executor',
      status: 'idle',
      tasksCompleted: 67,
      uptime: 21600,
      successRate: 92,
      recentTasks: [
        { id: 't6', name: 'Deploy update', status: 'completed', completedAt: now - 1800000 }
      ],
      activityTimeline: [
        { task: 'Task execution', type: 'working', startPercent: 0, widthPercent: 20, duration: 72000 },
        { task: 'Idle', type: 'idle', startPercent: 20, widthPercent: 80, duration: 288000 }
      ]
    },
    {
      id: 'monitor-1',
      name: 'System Monitor',
      type: 'monitor',
      status: 'working',
      currentTask: 'Monitoring system resources',
      tasksCompleted: 0,
      uptime: 86400,
      successRate: 100,
      recentTasks: [],
      activityTimeline: [
        { task: 'Continuous monitoring', type: 'working', startPercent: 0, widthPercent: 100, duration: 360000 }
      ]
    },
    {
      id: 'worker-3',
      name: 'Error Handler',
      type: 'worker',
      status: 'error',
      currentTask: 'Recovery in progress...',
      tasksCompleted: 23,
      uptime: 7200,
      successRate: 78,
      recentTasks: [
        { id: 't7', name: 'Error recovery', status: 'failed', completedAt: now - 30000 }
      ],
      activityTimeline: [
        { task: 'Error handling', type: 'error', startPercent: 85, widthPercent: 15, duration: 54000 },
        { task: 'Normal operation', type: 'working', startPercent: 0, widthPercent: 85, duration: 306000 }
      ]
    }
  ]
}

export function getSampleEvents(): ActivityEvent[] {
  const now = Date.now()
  return [
    { id: 'e1', agentId: 'orch-1', agentName: 'Main Orchestrator', type: 'task_started', message: 'Started workflow #457', timestamp: now - 5000 },
    { id: 'e2', agentId: 'worker-1', agentName: 'Code Analyzer', type: 'task_completed', message: 'Completed analysis of monitoring.py', timestamp: now - 30000 },
    { id: 'e3', agentId: 'worker-3', agentName: 'Error Handler', type: 'task_failed', message: 'Failed to recover connection', timestamp: now - 60000 },
    { id: 'e4', agentId: 'worker-2', agentName: 'Task Executor', type: 'agent_idle', message: 'Waiting for new tasks', timestamp: now - 120000 },
    { id: 'e5', agentId: 'orch-1', agentName: 'Main Orchestrator', type: 'task_completed', message: 'Completed workflow #456', timestamp: now - 180000 }
  ]
}

/** Why the agents could not be read (#21941). `server` and `network` can pass on their own; the others can't. */
export type AgentLoadFailure = 'session' | 'server' | 'network' | 'other'

export const AGENT_RETRY_BASE_MS = 2000
export const AGENT_RETRY_MAX_MS = 20000

function failureOf(e: unknown): AgentLoadFailure {
  if (isHttpError(e)) return e.status === 401 ? 'session' : e.status >= 500 ? 'server' : 'other'
  if (e instanceof RequestTimeoutError) return 'server'
  return e instanceof TypeError ? 'network' : 'other' // fetch reports an unreachable host as a TypeError
}

/** After a 401 for the token *sent*: forget it, unless the person has signed in again since. */
function forgetIfRejected(e: unknown, sent: string | null): void {
  if (sent && isHttpError(e) && e.status === 401 && readStoredAuthToken() === sent) forgetRejectedSession()
}

// ── Composable ────────────────────────────────────────────────────────────────

export function useAgentActivityData() {
  const agents = ref<ActivityAgent[]>([])
  const recentEvents = ref<ActivityEvent[]>([])
  // BUG1: surface load failures to the UI instead of silently showing samples.
  const failure = ref<AgentLoadFailure | null>(null)
  const loaded = ref(false)
  let retryTimer: ReturnType<typeof setTimeout> | undefined
  let failedAttempts = 0
  let running: Promise<void> | undefined
  const gone = new AbortController()
  // Optional widget: a failed read is handled here, so no console noise. A 401 is said in the widget, which offers the
  // sign-in, instead of taking the page away. A read ends with the widget, the client's own repeats included.
  const readOptions = { suppressErrorLog: true, keepSessionOn401: true, signal: gone.signal }

  if (getCurrentScope()) {
    onScopeDispose(() => {
      gone.abort()
      clearTimeout(retryTimer)
    })
  }

  function retryLater(): void {
    if (gone.signal.aborted) return
    const delay = backoffDelay(failedAttempts++, { base: AGENT_RETRY_BASE_MS, max: AGENT_RETRY_MAX_MS })
    clearTimeout(retryTimer)
    retryTimer = setTimeout(() => void fetchAgents(), delay)
  }

  /** One request at a time: whoever asks while it runs gets its answer, so a slow server is not asked again and again. */
  function fetchAgents(): Promise<void> {
    running ??= readAgents().finally(() => {
      running = undefined
    })
    return running
  }

  async function readAgents(): Promise<void> {
    clearTimeout(retryTimer)
    let answered = false
    const sent = readStoredAuthToken()
    try {
      const data: AgentStatusListResponse = await apiClient.get(
        `${getApiBase()}/agents/status`,
        readOptions,
      )
      answered = true
      agents.value = (data.agents ?? []).map(toAgent)
      failure.value = null
      failedAttempts = 0
    } catch (e) {
      // Visible empty/error state — do NOT fall back to fabricated sample data.
      agents.value = []
      failure.value = answered ? 'other' : failureOf(e) // an answer that can't be read says nothing about the network
      forgetIfRejected(e, sent)
      logger.debug('Agent status unavailable:', failure.value, e)
      if (failure.value === 'server' || failure.value === 'network') retryLater()
    }
    loaded.value = true
  }

  async function fetchEvents(): Promise<void> {
    const sent = readStoredAuthToken()
    try {
      // Issue #552: Fixed path - backend uses /api/analytics/agents/tasks/recent
      // (analytics_agents.py has prefix="/agents" and is included into analytics.py router)
      const data = await apiClient.get<{ tasks?: unknown[]; data?: { tasks?: unknown[] } }>(
        `${getApiBase()}/analytics/agents/tasks/recent?limit=10`,
        readOptions
      )
      // Backend returns tasks, not events - adapt response structure
      if (data.tasks || data.data?.tasks) {
        type RawTask = { id?: string; task_id?: string; status?: string; agent_id?: string; completed_at?: string; started_at?: string; details?: string; description?: string }
        const tasks = (data.tasks || data.data?.tasks) as RawTask[]
        recentEvents.value = tasks
          .map((task: RawTask) => ({
            id: task.id || task.task_id || crypto.randomUUID(),
            type: (task.status === 'completed' ? 'task_completed' : 'task_started') as ActivityEvent['type'],
            agentId: task.agent_id ?? '',
            agentName: task.agent_id ?? '',
            message: task.details || task.description || '',
            timestamp: task.completed_at
              ? new Date(task.completed_at).getTime()
              : task.started_at
                ? new Date(task.started_at).getTime()
                : Date.now()
          }))
          // #10502/#7: render newest-first so a stale entry can never lead the
          // feed (backend order is not guaranteed chronological).
          .sort((a, b) => b.timestamp - a.timestamp)
        return
      }
      recentEvents.value = []
    } catch (e) {
      // Empty feed on failure — no fabricated events.
      recentEvents.value = []
      forgetIfRejected(e, sent)
      logger.debug('Recent agent events unavailable:', e instanceof Error ? e.message : e)
    }
  }

  async function refresh(): Promise<void> {
    await Promise.all([fetchAgents(), fetchEvents()])
  }

  /** One turn of the widget's own polling: not before the person has signed in again, and no agents while the retry asks. */
  async function poll(): Promise<void> {
    if (failure.value === 'session' && !readStoredAuthToken()) return
    const retrying = failure.value === 'server' || failure.value === 'network'
    await (retrying ? fetchEvents() : refresh())
  }

  return {
    agents,
    recentEvents,
    failure,
    loaded,
    fetchAgents,
    fetchEvents,
    refresh,
    poll
  }
}
