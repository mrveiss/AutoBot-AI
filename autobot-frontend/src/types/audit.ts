// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * TypeScript types for Audit Logging Dashboard
 * Issue #578 - Audit Logging Dashboard GUI Integration
 */

import type { AuditQueryResponse } from '@autobot/ui'

/**
 * Audit result types matching backend AuditResult enum
 */
import type { IconName } from '@/components/ui/Icon.vue'
import type { components } from '@/types/generated/api'

export type AuditResult = 'success' | 'denied' | 'failed' | 'error' | 'attempted'

/**
 * Whether each result is still unfinished. Typed against {@link AuditResult}, so a new member cannot be
 * added without deciding which side it is on (#20665).
 */
const UNFINISHED_RESULT: Record<AuditResult, boolean> = {
  success: false,
  denied: false,
  failed: false,
  error: false,
  attempted: true,
}

/**
 * Whether an audit row says how an operation ended: a {@link AuditResult} other than `attempted`, the rows the
 * server's success rate is taken over (#21513). An `attempted` row records that an operation began, and a value
 * outside the vocabulary (`approved`, `verified`) is neither a success nor a failure. The wire row types `result`
 * as a plain string, hence the parameter.
 */
export function isTerminalAuditResult(result: string): boolean {
  return UNFINISHED_RESULT[result as AuditResult] === false
}

/**
 * The result a row counts and is styled as: the server's `result_group` (it knows that `failure` is a failed row),
 * else the stored word.
 */
export function auditResultKey(row: { result: string; result_group?: string | null }): string {
  return row.result_group ?? row.result
}

/**
 * One row as `GET /audit/logs` sends it: the generated `AuditEntryResponse`
 * (backend `api/schemas_audit.py`). `timestamp` is epoch SECONDS (a float),
 * the operation's data is in `details`, and there is no `metadata`,
 * `error_message` or `user_agent` field (#20173, #20176).
 */
export type AuditEntry = components['schemas']['AuditEntryResponse']

/** The API row under its wire-contract name; the same type as {@link AuditEntry}. */
export type AuditApiEntry = AuditEntry

/** An audit row's epoch-seconds timestamp as a Date (`new Date(seconds)` reads it as milliseconds). */
export function auditTimestampToDate(seconds: number): Date {
  return new Date(seconds * 1000)
}

/**
 * Query parameters for audit logs
 */
export interface AuditQueryParams {
  start_time?: string
  end_time?: string
  operation?: string
  /** Only the operations of this group (the server holds the list). */
  operation_group?: 'secret'
  user_id?: string
  session_id?: string
  vm_name?: string
  result?: AuditResult
  limit?: number
  offset?: number
}

/**
 * Audit log query response from backend (envelope declared once in the kit, #20173)
 */
export type AuditDashboardResponse<E = AuditEntry> = AuditQueryResponse<E, AuditQueryParams>

/**
 * `GET /audit/statistics` (backend `api/schemas_audit.py`): the server counts the audit log for a time range and
 * filters, so nothing here is derived from the rows a page has loaded (#21513). `success_rate` is absent when no
 * counted row has finished.
 */
export type AuditStatisticsResponse = components['schemas']['AuditStatisticsResponse']

/** The figures of {@link AuditStatisticsResponse}. */
export type AuditStatistics = components['schemas']['AuditStatisticsFigures']

/** The query of `GET /audit/statistics`: the list's time range and filters, without its result filter and paging. */
export type AuditStatisticsParams = Omit<AuditQueryParams, 'result' | 'limit' | 'offset'>

/**
 * Cleanup request payload
 */
export interface AuditCleanupRequest {
  days_to_keep: number
  confirm: boolean
}

/**
 * Cleanup response from backend
 */
export interface AuditCleanupResponse {
  success: boolean
  message: string
  days_retained: number
}

/**
 * Operation categories response from backend
 */
export interface AuditOperationsResponse {
  success: boolean
  categories: Record<string, string[]>
  total_operations: number
}

/**
 * Filter state for audit logs UI
 */
export interface AuditFilter {
  dateRange: 'today' | 'week' | 'month' | 'custom'
  startDate: string | null
  endDate: string | null
  operation: string | null
  userId: string | null
  sessionId: string | null
  vmName: string | null
  result: AuditResult | null
  limit: number
}

/**
 * Status display configuration for audit results
 */
export interface AuditResultConfig {
  label: string
  color: string
  icon: IconName
  bgClass: string
  textClass: string
}

/**
 * Map of audit results to display configuration
 */
export const AUDIT_RESULT_CONFIG: Record<AuditResult, AuditResultConfig> = {
  success: {
    label: 'Success',
    color: 'green',
    icon: 'check-circle',
    bgClass: 'bg-green-100',
    textClass: 'text-green-700'
  },
  denied: {
    label: 'Denied',
    color: 'red',
    icon: 'ban',
    bgClass: 'bg-autobot-pill-bad-bg',
    textClass: 'text-autobot-pill-bad-fg'
  },
  failed: {
    label: 'Failed',
    color: 'orange',
    icon: 'times-circle',
    bgClass: 'bg-orange-100',
    textClass: 'text-orange-700'
  },
  error: {
    label: 'Error',
    color: 'yellow',
    icon: 'exclamation-triangle',
    bgClass: 'bg-yellow-100',
    textClass: 'text-yellow-700'
  },
  attempted: {
    label: 'Attempted',
    color: 'blue',
    icon: 'clock',
    bgClass: 'bg-blue-100',
    textClass: 'text-blue-700'
  }
}

/**
 * Default filter values
 */
export const DEFAULT_AUDIT_FILTER: AuditFilter = {
  dateRange: 'today',
  startDate: null,
  endDate: null,
  operation: null,
  userId: null,
  sessionId: null,
  vmName: null,
  result: null,
  limit: 100
}

/**
 * The instant a `datetime-local` input's text names in the browser's time zone, as ISO 8601 with its offset. Sent
 * as typed, the text has no zone and the server reads it as UTC.
 */
export function localInputToIso(value: string): string {
  return new Date(value).toISOString()
}

/**
 * Helper to get date range for filter
 */
export function getDateRangeForFilter(
  range: AuditFilter['dateRange']
): { start: Date; end: Date } {
  const now = new Date()
  const end = new Date(now)
  let start: Date

  switch (range) {
    case 'today':
      start = new Date(now.getFullYear(), now.getMonth(), now.getDate())
      break
    case 'week':
      start = new Date(now.getTime() - 7 * 24 * 60 * 60 * 1000)
      break
    case 'month':
      start = new Date(now.getTime() - 30 * 24 * 60 * 60 * 1000)
      break
    default:
      start = new Date(now.getTime() - 24 * 60 * 60 * 1000)
  }

  return { start, end }
}
