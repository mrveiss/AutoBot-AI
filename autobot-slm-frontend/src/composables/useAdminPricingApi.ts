// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Model pricing on the main backend (api/admin_pricing.py): the refresh status per price source, a refresh on
 * demand, and manual price overrides. Moved from the main app with its screen (#16825, #17815).
 */

import { createAutobotBackendClient } from '@/composables/useAutobotApi'

export interface ProviderRefreshStatus {
  last_attempt_at: string | null
  last_refresh_at: string | null
  success: boolean
  model_count: number
}

export interface RefreshSummary {
  written?: number
  indexed?: number
}

/** Body of PUT /admin/pricing/{provider}/{model} (api/schemas_pricing.py). A cache price is left out, never null. */
export interface PricingOverrideInput {
  input_per_1m: number
  output_per_1m: number
  cache_read_per_1m?: number
  cache_write_per_1m?: number
}

const overridePath = (provider: string, model: string) =>
  `/admin/pricing/${encodeURIComponent(provider)}/${encodeURIComponent(model)}`

export function useAdminPricingApi() {
  const client = createAutobotBackendClient()

  async function fetchStatus(): Promise<Record<string, ProviderRefreshStatus>> {
    const data: { providers?: Record<string, ProviderRefreshStatus> } = await client.get('/admin/pricing/status')
    return data.providers ?? {}
  }

  async function refreshNow(): Promise<RefreshSummary> {
    return await client.post('/admin/pricing/refresh')
  }

  /** False when the backend answers that it could not store the override. */
  async function setOverride(provider: string, model: string, body: PricingOverrideInput): Promise<boolean> {
    const data: { stored?: boolean } = await client.put(overridePath(provider, model), body)
    return data.stored !== false
  }

  /** False when there was no override to remove. */
  async function deleteOverride(provider: string, model: string): Promise<boolean> {
    const data: { deleted?: boolean } = await client.delete(overridePath(provider, model))
    return data.deleted !== false
  }

  return { fetchStatus, refreshNow, setOverride, deleteOverride }
}
