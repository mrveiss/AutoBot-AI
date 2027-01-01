// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Operator control over the background schedulers on the main backend (api/scheduler_toggles.py, administrators
 * only). Moved from the main app with its panel (#12820, #17813).
 */

import { createAutobotBackendClient } from '@/composables/useAutobotApi'

/** One background job's registry metadata plus its resolved state. */
export interface SchedulerState {
  name: string
  /** What the job actually does right now: the override if set, else the default. */
  enabled: boolean
  /** Declared default, applied when no operator override exists. */
  default_enabled: boolean
  /** True when an operator override is stored. */
  override_active: boolean
  runtime: string
  description: string
  /** Set when the job deliberately does not run. */
  inert_reason: string | null
}

export interface SchedulerToggleResult {
  name: string
  enabled: boolean
  override_active: boolean
}

export function useSchedulerTogglesApi() {
  const client = createAutobotBackendClient()

  async function list(): Promise<SchedulerState[]> {
    const data: { schedulers?: SchedulerState[] } = await client.get('/admin/schedulers')
    return data.schedulers ?? []
  }

  async function set(name: string, enabled: boolean): Promise<SchedulerToggleResult> {
    return await client.put(`/admin/schedulers/${encodeURIComponent(name)}`, { enabled })
  }

  async function reset(name: string): Promise<SchedulerToggleResult> {
    return await client.delete(`/admin/schedulers/${encodeURIComponent(name)}`)
  }

  return { list, set, reset }
}
