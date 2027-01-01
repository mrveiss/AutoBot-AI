// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Request and response shapes of the SLM `/orchestration` endpoints (#838). */

import type { components } from '@/types/generated/api'

export interface ServiceDefinition {
  name: string
  service_type: string
  default_host: string
  default_port: number
  systemd_service: string | null
  description: string
  health_check_type: string
}

// POST /api/orchestration/services/{name}/{start,stop,restart}
// (autobot-slm-backend/models/schemas.py:841).
//
// `Partial<>` rather than a bare alias: `force` carries a server-side default
// (`default=False`), and openapi-typescript emits defaulted fields as REQUIRED
// because the *response* always has them. On a request body that is backwards —
// every field of this model is optional to send. `Omit`/`Pick` cannot be used
// here: the generated types are intersected with an `additionalProperties`
// index signature, so `keyof` is `string | number` and those helpers collapse
// the named members away. `Partial` is homomorphic and preserves them.
export type ServiceActionRequest = Partial<
  components['schemas']['ServiceActionRequest']
>

// POST /api/orchestration/services/{name}/migrate
// (autobot-slm-backend/models/schemas.py, ServiceMigrateRequest)
export type ServiceMigrateRequest = components['schemas']['ServiceMigrateRequest']

export interface ServiceActionResponse {
  service_name: string
  action: string
  success: boolean
  message: string
  node_id: string | null
  host: string | null
}

export interface FleetServiceEntry {
  status: string
  host: string
  port: number
  message: string
}

/**
 * GET /api/orchestration/status (autobot-slm-backend/api/orchestration.py:75).
 *
 * The backend declares `services: dict` (`orchestration.py:79`) with no value
 * model, so the contract can only say `{ [key: string]: unknown }`. Deriving
 * that verbatim would delete a real, load-bearing guarantee — every consumer
 * reads `.status`/`.host`/`.port` off the entries. The intersection keeps the
 * derivation for the scalar fields (so a renamed/added count is caught) while
 * pinning the element shape the endpoint actually builds.
 */
export type FleetStatusResponse = components['schemas']['FleetStatusResponse'] & {
  services: Record<string, FleetServiceEntry>
}

// POST /api/orchestration/{start,stop,restart}-all
// (autobot-slm-backend/api/orchestration.py:84). `exclude` has a
// `default_factory=list`, so it is optional to send — see ServiceActionRequest.
export type BulkActionRequest = Partial<components['schemas']['BulkActionRequest']>

export interface BulkActionResult {
  success: boolean
  message?: string
  stop_success?: boolean
  stop_message?: string
  start_success?: boolean
  start_message?: string
}

// POST /api/orchestration/{start,stop,restart}-all
// (autobot-slm-backend/api/orchestration.py:93). `results` is a bare `dict`
// server-side (`orchestration.py:97`) — same reasoning as FleetStatusResponse.
export type BulkActionResponse = components['schemas']['BulkActionResponse'] & {
  results: Record<string, BulkActionResult>
}

/**
 * PATCH /api/orchestration/services/{name}/category
 * (autobot-slm-backend/api/orchestration.py:131).
 *
 * The server constrains the value with `pattern="^(autobot|system)$"`
 * (`orchestration.py:134`), but a Pydantic `pattern` is emitted as a JSON
 * Schema `pattern` and openapi-typescript can only render that as `string`.
 * The narrowing therefore restates a real server-side constraint that the
 * generated type is structurally unable to carry — sending anything else is a
 * guaranteed 422 — so it is kept rather than widened.
 */
export type ServiceCategoryUpdate = components['schemas']['ServiceCategoryUpdate'] & {
  category: 'autobot' | 'system'
}
