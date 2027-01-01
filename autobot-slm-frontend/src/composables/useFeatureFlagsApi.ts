// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Access control enforcement and its violation figures on the main backend (api/feature_flags.py, every route
 * for administrators only). Moved from the main app with its panel (#580, #17813).
 */

import { createAutobotBackendClient } from '@/composables/useAutobotApi'

export type EnforcementMode = 'disabled' | 'log_only' | 'enforced'

export const ENFORCEMENT_MODES: EnforcementMode[] = ['disabled', 'log_only', 'enforced']

/** One colour per mode, shared by the history and the endpoint overrides. */
export const ENFORCEMENT_VARIANT: Record<EnforcementMode, 'neutral' | 'warning' | 'success'> = {
  disabled: 'neutral',
  log_only: 'warning',
  enforced: 'success',
}

export interface HistoryEntry {
  timestamp: string
  mode: EnforcementMode
  changed_by: string
}

export interface FeatureFlagsStatus {
  current_mode: EnforcementMode
  history: HistoryEntry[]
  endpoint_overrides: Record<string, EnforcementMode>
  total_endpoints_configured: number
}

export interface ViolationRecord {
  id: string
  username: string
  actual_owner: string
  endpoint: string
  timestamp: number
}

export interface ViolationStatistics {
  total_violations: number
  period_days: number
  by_endpoint: Record<string, number>
  by_user: Record<string, number>
  by_day: Record<string, number>
  current_mode: EnforcementMode
  daily_change_percent?: number
  recent_violations?: ViolationRecord[]
}

/** The backend's `{ success, data, message }` body. A non-2xx throws instead. */
export interface AdminReply<T = unknown> {
  success: boolean
  message?: string
  data?: T
}

export function useFeatureFlagsApi() {
  const client = createAutobotBackendClient()

  async function getStatus(): Promise<AdminReply<FeatureFlagsStatus>> {
    return await client.get('/admin/feature-flags/status')
  }

  async function setMode(mode: EnforcementMode): Promise<AdminReply> {
    return await client.put('/admin/feature-flags/enforcement-mode', { mode })
  }

  async function setEndpointMode(endpoint: string, mode: EnforcementMode): Promise<AdminReply> {
    return await client.put(`/admin/feature-flags/endpoint/${encodeURIComponent(endpoint)}`, { mode })
  }

  async function removeEndpointMode(endpoint: string): Promise<AdminReply> {
    return await client.delete(`/admin/feature-flags/endpoint/${encodeURIComponent(endpoint)}`)
  }

  async function getMetrics(days: number): Promise<AdminReply<ViolationStatistics>> {
    return await client.get(`/admin/access-control/metrics?days=${days}&include_details=true`)
  }

  // Served and admin only; no screen shows these three yet.
  async function getEndpointMetrics(endpoint: string, days = 7): Promise<AdminReply> {
    return await client.get(`/admin/access-control/endpoint/${encodeURIComponent(endpoint)}?days=${days}`)
  }

  async function getUserMetrics(username: string, days = 7): Promise<AdminReply> {
    return await client.get(`/admin/access-control/user/${encodeURIComponent(username)}?days=${days}`)
  }

  async function cleanupMetrics(): Promise<AdminReply> {
    return await client.post('/admin/access-control/cleanup')
  }

  return {
    getStatus,
    setMode,
    setEndpointMode,
    removeEndpointMode,
    getMetrics,
    getEndpointMetrics,
    getUserMetrics,
    cleanupMetrics,
  }
}
