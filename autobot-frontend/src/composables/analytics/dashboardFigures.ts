// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Maps the responses behind the overview cards to what they show (#24631).
 *
 * Every card holds measured figures only: a figure
 * the backend did not send is `null` or absent, never 0 and never worked out
 * from something else.
 */

type Json = Record<string, unknown>

export interface SystemOverviewData {
  /** Calls counted since the backend started: a total, not a rate. */
  api_requests_total: number | null
  /** Milliseconds; `null` until a call has been timed. */
  average_response_time: number | null
  active_connections: number | null
  system_health: string | null
}

export interface CommunicationPatternsData {
  /** Calls counted since the backend started: a total, not a rate. */
  api_calls_total: number | null
  /** Milliseconds; `null` until a call has been timed. */
  average_response_time: number | null
  /** WebSocket events counted since the backend started, of every type. */
  websocket_events: number | null
  unique_endpoints: number | null
}

export interface PerformanceMetricsData {
  /** Average score of the performance analyses run; absent when none ran. */
  efficiency_score?: number
  /** Percent, of the backend's host. */
  cpu_usage?: number
  /** Percent, of the backend's host. */
  memory_percent?: number
  /** Seconds the monitoring has been running; absent when it is not. */
  uptime_seconds?: number
}

const num = (v: unknown): number | null =>
  typeof v === 'number' && Number.isFinite(v) ? v : null

const obj = (v: unknown): Json => (v && typeof v === 'object' ? (v as Json) : {})

/** Milliseconds, from the average in seconds; `null` while no call was counted. */
const averageMs = (result: Json): number | null => {
  const seconds = num(result.total_api_calls) ? num(result.avg_response_time) : null
  return seconds === null ? null : Math.round(seconds * 1000)
}

export function buildSystemOverview(result: Json): SystemOverviewData {
  const comm = obj(result.communication_patterns)
  const health = obj(result.system_health)
  const realtime = obj(obj(result.realtime_metrics).active_connections)
  const websockets = obj(obj(result.usage_statistics).websocket_usage)
  return {
    api_requests_total: num(comm.total_api_calls),
    average_response_time: averageMs(comm),
    active_connections: num(realtime.value) ?? num(websockets.active_connections),
    system_health: typeof health.status === 'string' ? health.status : null,
  }
}

export function buildCommunicationPatterns(result: Json): CommunicationPatternsData {
  const activity = result.websocket_activity
  return {
    api_calls_total: num(result.total_api_calls),
    average_response_time: averageMs(result),
    websocket_events: activity && typeof activity === 'object'
      ? Object.values(activity).reduce<number>((sum, count) => sum + (num(count) ?? 0), 0)
      : null,
    unique_endpoints: num(result.unique_endpoints),
  }
}

/** `null` when none of the three responses holds a measured figure. */
export function buildPerformanceMetrics(
  summary: Json | null,
  monitoring: Json | null,
  overview: Json | null,
): PerformanceMetricsData | null {
  const host = obj(overview?.system_health)
  const score = num(summary?.total_analyses) ? num(summary?.average_score) : null
  const uptime = num(monitoring?.uptime_seconds)
  const figures: [keyof PerformanceMetricsData, number | null][] = [
    ['efficiency_score', score === null ? null : Math.round(score)],
    ['cpu_usage', num(host.cpu_usage)],
    ['memory_percent', num(host.memory_usage)],
    ['uptime_seconds', uptime ? Math.round(uptime) : null],
  ]
  const measured = figures.filter(([, value]) => value !== null)
  return measured.length ? (Object.fromEntries(measured) as PerformanceMetricsData) : null
}
