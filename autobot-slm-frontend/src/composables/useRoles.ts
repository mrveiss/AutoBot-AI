// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Roles Composable (Issue #779)
 *
 * Provides API integration for role management.
 */

import { ref, reactive } from 'vue'
import { makeAxiosCompatClient } from '@/utils/slmApiCompat'
import type { components } from '@/types/generated/api'
import i18n from '@/i18n'
import { SYNC_RUN_ERROR_LIMIT, SYNC_RUN_POLL_MS } from '@/constants/api-timeouts'
import { noteSyncActions, type SyncAction } from './syncActions'

/**
 * GET /api/roles. The contract types the two lists as `unknown[]` (`list` without an item type in
 * `RoleDefinitionResponse`, autobot-slm-backend/api/roles.py) and marks fields that are always sent as optional,
 * so this one is written out.
 */
export interface Role {
  name: string
  display_name: string | null
  sync_type: string | null
  source_paths: string[]
  target_path: string
  systemd_service: string[] | null // #16025: a role can own >1 systemd unit
  auto_restart: boolean
  health_check_port: number | null
  health_check_path: string | null
  pre_sync_cmd: string | null
  post_sync_cmd: string | null
  required: boolean
  degraded_without: string[]
  ansible_playbook: string | null
}

// #16025: systemd_service became a sequence (a role can own >1 unit, e.g. the
// backend role's autobot-backend + autobot-celery). Both role-management
// views (RolesView.vue, OrchestrationView.vue) edit it as one comma-separated
// text field, same as source_paths/degraded_without -- shared here so the
// array<->text conversion is not reimplemented, and diverging, in each view.
export function joinSystemdUnits(units: string[] | null | undefined): string {
  return (units || []).join(', ')
}

export function parseSystemdUnits(input: string): string[] | null {
  const units = input.split(',').map((s) => s.trim()).filter(Boolean)
  return units.length > 0 ? units : null
}

export interface NodeRoleItem {
  role_name: string
  assignment_type: string
  status: string
  current_version: string | null
  last_synced_at: string | null
  last_error: string | null
  // #14676: roles that reach no ansible group and have no dedicated playbook,
  // so the assignment succeeded but nothing will ever deploy them. Optional:
  // older backends do not send it.
  unreachable_roles?: string[]
}

// GET /api/nodes/{node_id}/detected-roles -> NodeRolesInfo.listening_ports
// (autobot-slm-backend/models/schemas.py:97). Derived: the hand-written copy
// omitted `address`, the bind interface added by GH#11224 and consumed by the
// security-posture audit, so the UI could never reach it.
export type PortInfo = components['schemas']['PortInfo']

export interface NodeRolesInfo {
  node_id: string
  detected_roles: string[]
  role_versions: Record<string, string>
  listening_ports: PortInfo[]
  roles: NodeRoleItem[]
}

export interface RoleSyncResult {
  success: boolean
  message: string
  role_name?: string
  commit?: string
  nodes_synced?: number
  results?: Array<{
    node_id: string
    success: boolean
    message: string
  }>
  /** `running`: the sync goes on after this answer; ask for `run_id`. */
  status?: 'running' | 'finished'
  run_id?: string
  actions?: SyncAction[]
}

type SyncRun = components['schemas']['PostSyncRunResponse']

export interface FleetHealth {
  health: 'healthy' | 'degraded' | 'critical'
  required_down: string[]
  optional_down: string[]
  detail: string
}

export interface PlaybookMigrateResult {
  success: boolean
  role: string
  target_node_id: string
  playbook: string
  output: string
  returncode: number
}

// Post-sync action types (Issue #1243)

/**
 * The four categories the backend actually emits.
 *
 * `PostSyncAction.category` is declared `str` in the contract
 * (`autobot-slm-backend/api/roles.py:115`) with no pattern or enum, so the
 * generated schema widens it to `string`. Every construction site is
 * enumerable and exhaustive — `roles.py:506` (schema), `:517` (build),
 * `:528` (install), `:539` (restart) — so the narrowing below is a checked
 * fact about the server, not an assumption. `OrchestrationView.vue:439`
 * branches on the literal `'restart'` and relies on it.
 */
export type PostSyncActionCategory = 'build' | 'restart' | 'schema' | 'install'

// GET /api/roles/node-actions/{node_id} (autobot-slm-backend/api/roles.py:110)
export type PostSyncAction = components['schemas']['PostSyncAction'] & {
  category: PostSyncActionCategory
}

// GET /api/roles/node-actions/{node_id} (autobot-slm-backend/api/roles.py:121)
export type NodeActionsResponse = components['schemas']['NodeActionsResponse'] & {
  actions: PostSyncAction[]
}

export interface ExecuteActionResult {
  success: boolean
  node_id: string
  role_name: string
  category: string
  output: string
}

// Decommission types (Issue #1369)
// GET /api/nodes/{node_id}/decommission/preflight
// (autobot-slm-backend/models/schemas.py:2272)
export type DecommissionRoleInfo = components['schemas']['DecommissionRoleInfo']

export interface DecommissionPreflight {
  can_proceed: boolean
  must_migrate: DecommissionRoleInfo[]
  should_migrate: DecommissionRoleInfo[]
  safe_to_remove: DecommissionRoleInfo[]
}

// =============================================================================
// slmApiClient adapter (#12420 Phase 2 batch 7 → consolidated in #12654)
//
// useRoles historically owned its own axios instance; the Phase-2 migration
// routed every call through the canonical `slmApiClient` via a thin axios-compat
// adapter. That adapter now lives in `utils/slmApiCompat.ts` (shared with
// useSlmApi). `arrays: true` preserves this composable's serialisation of array
// params as repeated `key[]=value` (syncRole's `node_ids`).
// =============================================================================

const client = makeAxiosCompatClient({ arrays: true })

export function useRoles() {
  const roles = ref<Role[]>([])
  const isLoading = ref(false)
  const error = ref<string | null>(null)
  const fleetHealth = ref<FleetHealth | null>(null)

  /** Resolves true only when the read succeeded; false means it failed (see `error`). */
  async function fetchRoles(): Promise<boolean> {
    isLoading.value = true
    error.value = null

    try {
      const response = await client.get<Role[]>('/roles')
      roles.value = response.data
      return true
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      error.value = err.response?.data?.detail || err.message || 'Failed to fetch roles'
      return false
    } finally {
      isLoading.value = false
    }
  }

  async function getNodeRoles(nodeId: string): Promise<NodeRolesInfo | null> {
    try {
      const response = await client.get<NodeRolesInfo>(
        `/nodes/${nodeId}/detected-roles`
      )
      return response.data
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      error.value = err.response?.data?.detail || err.message || 'Failed to fetch node roles'
      return null
    }
  }

  async function assignRole(
    nodeId: string,
    roleName: string,
    assignmentType: string = 'manual'
  ): Promise<NodeRoleItem | null> {
    try {
      const response = await client.post<NodeRoleItem>(
        `/nodes/${nodeId}/detected-roles`,
        { role_name: roleName, assignment_type: assignmentType }
      )
      return response.data
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      error.value = err.response?.data?.detail || err.message || 'Failed to assign role'
      return null
    }
  }

  async function removeRole(
    nodeId: string,
    roleName: string,
    backup = false,
  ): Promise<{ success: boolean; message?: string; backup_path?: string }> {
    try {
      const response = await client.delete<{
        success: boolean
        message: string
        backup_path?: string
      }>(`/nodes/${nodeId}/detected-roles/${roleName}`, {
        params: { backup },
      })
      return response.data
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      const msg = err.response?.data?.detail || err.message || 'Failed to remove role'
      error.value = msg
      return { success: false, message: msg }
    }
  }

  async function createRole(roleData: Partial<Role>): Promise<Role | null> {
    try {
      const response = await client.post<Role>('/roles', roleData)
      return response.data
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      error.value = err.response?.data?.detail || err.message || 'Failed to create role'
      return null
    }
  }

  async function updateRole(roleName: string, roleData: Partial<Role>): Promise<Role | null> {
    try {
      const response = await client.put<Role>(`/roles/${roleName}`, roleData)
      return response.data
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      error.value = err.response?.data?.detail || err.message || 'Failed to update role'
      return null
    }
  }

  async function deleteRole(roleName: string): Promise<boolean> {
    try {
      await client.delete(`/roles/${roleName}`)
      return true
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      error.value = err.response?.data?.detail || err.message || 'Failed to delete role'
      return false
    }
  }

  /** Wait for a sync that outlasts its request (#23661). There is no time limit; only lost contact ends it,
   *  or a server that no longer knows the run: it restarted before the first step was recorded. */
  async function followSyncRun(runId: string): Promise<RoleSyncResult> {
    let failures = 0
    for (;;) {
      await new Promise((resolve) => setTimeout(resolve, SYNC_RUN_POLL_MS))
      let run: SyncRun
      try {
        run = (await client.get<SyncRun>(`/code-sync/post-sync-runs/${runId}`)).data
        failures = 0
      } catch (e: unknown) {
        if ((e as { response?: { status?: number } }).response?.status === 404) {
          return { success: false, message: i18n.global.t('codeSyncView.syncEndUnknown'), nodes_synced: 0, run_id: runId }
        }
        failures += 1
        if (failures >= SYNC_RUN_ERROR_LIMIT) throw e
        continue
      }
      noteSyncActions(run)
      if (run.status === 'running') continue
      return {
        success: run.success === true,
        message: run.message ?? '',
        nodes_synced: run.nodes_synced ?? 0,
        results: run.results ?? [],
        run_id: runId,
      }
    }
  }

  async function syncRole(
    roleName: string,
    nodeIds?: string[],
    restart: boolean = true
  ): Promise<RoleSyncResult> {
    try {
      const params: Record<string, unknown> = { restart }
      if (nodeIds && nodeIds.length > 0) {
        params.node_ids = nodeIds
      }
      const response = await client.post<RoleSyncResult>(
        `/code-sync/roles/${roleName}/sync`,
        null,
        { params }
      )
      const { status, run_id: runId } = response.data
      if (status === 'running' && runId) return await followSyncRun(runId)
      return noteSyncActions(response.data)
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      return {
        success: false,
        message: err.response?.data?.detail || err.message || 'Sync failed',
        nodes_synced: 0,
      }
    }
  }

  async function pullFromSource(): Promise<{ success: boolean; message: string; commit: string | null }> {
    try {
      const response = await client.post<{ success: boolean; message: string; commit: string | null }>(
        '/code-sync/pull'
      )
      return response.data
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      return {
        success: false,
        message: err.response?.data?.detail || err.message || 'Pull failed',
        commit: null,
      }
    }
  }

  /** Resolves true only when the read succeeded; false means it failed (see `error`). */
  async function fetchFleetHealth(): Promise<boolean> {
    try {
      const response = await client.get<FleetHealth>('/roles/fleet-health')
      fleetHealth.value = response.data
      return true
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      error.value = err.response?.data?.detail || err.message || 'Failed to fetch fleet health'
      return false
    }
  }

  async function migrateRole(
    roleName: string,
    targetNodeId: string
  ): Promise<PlaybookMigrateResult | null> {
    try {
      const response = await client.post<PlaybookMigrateResult>(
        `/roles/${roleName}/migrate`,
        { target_node_id: targetNodeId }
      )
      return response.data
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      error.value = err.response?.data?.detail || err.message || 'Migration failed'
      return null
    }
  }

  // Post-sync actions (Issue #1243)
  async function fetchNodeActions(
    nodeId: string
  ): Promise<NodeActionsResponse | null> {
    try {
      const resp = await client.get<NodeActionsResponse>(
        `/roles/node-actions/${nodeId}`
      )
      return resp.data
    } catch (e: unknown) {
      const err = e as {
        response?: { data?: { detail?: string } }
        message?: string
      }
      error.value =
        err.response?.data?.detail ||
        err.message ||
        'Failed to fetch node actions'
      return null
    }
  }

  async function executeNodeAction(
    nodeId: string,
    roleName: string,
    category: string
  ): Promise<ExecuteActionResult | null> {
    try {
      const resp = await client.post<ExecuteActionResult>(
        `/roles/node-actions/${nodeId}/execute`,
        { role_name: roleName, category }
      )
      return resp.data
    } catch (e: unknown) {
      const err = e as {
        response?: { data?: { detail?: string } }
        message?: string
      }
      error.value =
        err.response?.data?.detail ||
        err.message ||
        'Failed to execute action'
      return null
    }
  }

  // Decommission API (Issue #1369)
  async function decommissionPreflight(
    nodeId: string
  ): Promise<DecommissionPreflight | null> {
    try {
      const resp = await client.get<DecommissionPreflight>(
        `/nodes/${nodeId}/decommission/preflight`
      )
      return resp.data
    } catch (e: unknown) {
      const err = e as {
        response?: { data?: { detail?: string } }
        message?: string
      }
      error.value =
        err.response?.data?.detail ||
        err.message ||
        'Failed to fetch decommission preflight'
      return null
    }
  }

  async function decommissionNode(
    nodeId: string,
    backup: boolean,
    confirmNodeId: string
  ): Promise<{ success: boolean; message?: string; deployment_id?: string; output?: string }> {
    try {
      const resp = await client.post<{
        success: boolean
        message: string
        deployment_id: string
        output: string
      }>(`/nodes/${nodeId}/decommission`, {
        backup,
        confirm_node_id: confirmNodeId,
      })
      return resp.data
    } catch (e: unknown) {
      const err = e as {
        response?: { data?: { detail?: string } }
        message?: string
      }
      const msg =
        err.response?.data?.detail ||
        err.message ||
        'Decommission failed'
      error.value = msg
      return { success: false, message: msg }
    }
  }

  async function reenrollNode(
    nodeId: string
  ): Promise<{ success: boolean; message?: string }> {
    try {
      const resp = await client.post<{
        success: boolean
        message: string
      }>(`/nodes/${nodeId}/reenroll`)
      return resp.data
    } catch (e: unknown) {
      const err = e as {
        response?: { data?: { detail?: string } }
        message?: string
      }
      const msg =
        err.response?.data?.detail ||
        err.message ||
        'Re-enrollment failed'
      error.value = msg
      return { success: false, message: msg }
    }
  }

  return reactive({
    roles,
    isLoading,
    error,
    fleetHealth,
    fetchRoles,
    getNodeRoles,
    assignRole,
    removeRole,
    createRole,
    updateRole,
    deleteRole,
    syncRole,
    pullFromSource,
    fetchFleetHealth,
    migrateRole,
    fetchNodeActions,
    executeNodeAction,
    decommissionPreflight,
    decommissionNode,
    reenrollNode,
  })
}
