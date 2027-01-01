// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Shared LLC status types and display mappings (GH#9909).
 *
 * Consolidates the status unions, status-dot color maps, and raw
 * run-status mappings previously duplicated across OrgTreeNode.vue,
 * CompanyTreeNode.vue, and CompanyDashboard.vue.
 *
 * No generated LLC run-status type exists under src/types or src/api, so
 * the unions below are the single source of truth for the frontend.
 */

/** Display status for an LLC agent (org-chart node / dashboard agent grid).
 * 'terminated' is a permanent stop set by the controls terminate endpoint
 * (backend agent_org_nodes.status). */
export type AgentDisplayStatus = 'active' | 'idle' | 'error' | 'paused' | 'terminated'

/** Display status for a heartbeat-run row. */
export type RunDisplayStatus = 'running' | 'done' | 'failed'

/**
 * Agent status → tailwind status-dot color.
 * Exact map shared verbatim by OrgTreeNode.vue and CompanyDashboard.vue
 * ('paused' and any unknown status fall through to gray).
 */
export function agentStatusColor(status: string): string {
  if (status === 'active') return 'bg-green-500'
  if (status === 'idle') return 'bg-yellow-400'
  if (status === 'error') return 'bg-red-500'
  if (status === 'terminated') return 'bg-gray-600'
  return 'bg-gray-400'
}

/**
 * Company status → tailwind status-dot color (CompanyTreeNode.vue).
 * NOTE: intentionally different from agentStatusColor — companies have no
 * 'idle'/'error' states, 'paused' is yellow, and 'inactive'/unknown is gray.
 */
export function companyStatusColor(status: string): string {
  if (status === 'active') return 'bg-green-500'
  if (status === 'paused') return 'bg-yellow-400'
  return 'bg-gray-400'
}

/** Goal status (backend `GoalStatus`) → badge classes; a status this build does not know is neutral. */
export function goalStatusBadgeClass(status: string): string {
  if (status === 'active') return 'bg-green-100 text-green-700'
  if (status === 'achieved') return 'bg-blue-100 text-blue-700'
  if (status === 'on_hold') return 'bg-yellow-100 text-yellow-700'
  if (status === 'cancelled') return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
  return 'bg-autobot-bg-tertiary text-autobot-text-secondary'
}

/** Run states that ended badly. `timed_out` is on rows written before #14772, as `succeeded` is below. */
const ERROR_RUN_STATUSES = new Set(['failed', 'timeout', 'timed_out', 'stalled', 'interrupted'])

/** Raw heartbeat-run status → agent display status; the org chart's backend mapping is the same. */
export function runStatusToAgentStatus(s: string | null): AgentDisplayStatus {
  if (s === 'running') return 'active'
  if (s !== null && ERROR_RUN_STATUSES.has(s)) return 'error'
  return 'idle'
}

/** Raw heartbeat-run status → run display status ('completed' → 'done'). */
export function runStatusToRunDisplayStatus(s: string): RunDisplayStatus {
  return s === 'completed' || s === 'succeeded' ? 'done' : s === 'running' ? 'running' : 'failed'
}
