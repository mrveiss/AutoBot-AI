// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The one set of SLM monitoring thresholds, poll intervals, query windows and page sizes (#22161).
 *
 * Every monitoring view colours a usage percentage and refreshes on a timer. They used to carry
 * their own literals (CPU was 90/70 on four screens and 80/60 on the admin tab, so one value
 * showed two colours). Each value is a build-time `VITE_*` setting: Vite inlines it when the
 * frontend is built, so retuning one means rebuilding and republishing the frontend. Query windows
 * and page sizes are fixed: the server bounds them, so a larger build setting would be refused.
 */
import { getEnvPositiveInt } from '@autobot/ui'

const env = import.meta.env

/** A usage percentage (CPU, memory, disk, GPU) at or above this is a warning. */
export const USAGE_WARN_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_USAGE_WARN_PERCENT', 70)
/** A usage percentage at or above this is critical. */
export const USAGE_CRITICAL_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_USAGE_CRITICAL_PERCENT', 90)

/** Fleet health percentage at or above this is healthy; at or above the warn line is degraded. */
export const FLEET_HEALTHY_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_FLEET_HEALTHY_PERCENT', 90)
export const FLEET_DEGRADED_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_FLEET_DEGRADED_PERCENT', 70)

/** An error rate (percent of requests) at or above these is a warning, then critical. */
export const ERROR_RATE_WARN_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_ERROR_RATE_WARN_PERCENT', 1)
export const ERROR_RATE_CRITICAL_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_ERROR_RATE_CRITICAL_PERCENT', 5)

/** A response time in milliseconds at or above these is a warning, then critical. */
export const LATENCY_WARN_MS = getEnvPositiveInt(env, 'VITE_SLM_LATENCY_WARN_MS', 200)
export const LATENCY_CRITICAL_MS = getEnvPositiveInt(env, 'VITE_SLM_LATENCY_CRITICAL_MS', 1_000)

/** A device temperature in degrees Celsius at or above these is a warning, then critical. */
export const TEMPERATURE_WARN_C = getEnvPositiveInt(env, 'VITE_SLM_TEMPERATURE_WARN_C', 60)
export const TEMPERATURE_CRITICAL_C = getEnvPositiveInt(env, 'VITE_SLM_TEMPERATURE_CRITICAL_C', 75)

/** The mean compliance of all SLOs: at or above the first is healthy, at or above the second at risk. */
export const SLO_COMPLIANCE_HEALTHY_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_SLO_HEALTHY_PERCENT', 99)
export const SLO_COMPLIANCE_DEGRADED_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_SLO_DEGRADED_PERCENT', 95)
/**
 * One SLO against its own target: this many points below it is still at risk, not yet breached.
 * A different concept from the two lines above, which judge the mean with no target of its own.
 */
export const SLO_AT_RISK_MARGIN_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_SLO_AT_RISK_MARGIN', 1)

/** Utilisation points between the busiest and the idlest NPU worker above which rebalancing is advised. */
export const NPU_SPREAD_MODERATE_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_NPU_SPREAD_MODERATE_PERCENT', 20)
export const NPU_SPREAD_HIGH_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_NPU_SPREAD_HIGH_PERCENT', 40)

/** A worker's queue as a percentage of the longest queue: where its bar turns warning, then bad. */
export const QUEUE_SHARE_WARN_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_QUEUE_SHARE_WARN_PERCENT', 30)
export const QUEUE_SHARE_CRITICAL_PERCENT = getEnvPositiveInt(env, 'VITE_SLM_QUEUE_SHARE_CRITICAL_PERCENT', 70)

/** A lower line at or above its upper line makes the middle band empty; refuse it at load. */
export function assertOrderedThresholds(lower: number, upper: number, label: string): void {
  if (lower >= upper) {
    throw new Error(`${label}: lower threshold (${lower}) must be below upper threshold (${upper})`)
  }
}

assertOrderedThresholds(USAGE_WARN_PERCENT, USAGE_CRITICAL_PERCENT, 'VITE_SLM_USAGE_WARN_PERCENT / VITE_SLM_USAGE_CRITICAL_PERCENT')
assertOrderedThresholds(FLEET_DEGRADED_PERCENT, FLEET_HEALTHY_PERCENT, 'VITE_SLM_FLEET_DEGRADED_PERCENT / VITE_SLM_FLEET_HEALTHY_PERCENT')
assertOrderedThresholds(ERROR_RATE_WARN_PERCENT, ERROR_RATE_CRITICAL_PERCENT, 'VITE_SLM_ERROR_RATE_*')
assertOrderedThresholds(LATENCY_WARN_MS, LATENCY_CRITICAL_MS, 'VITE_SLM_LATENCY_*')
assertOrderedThresholds(TEMPERATURE_WARN_C, TEMPERATURE_CRITICAL_C, 'VITE_SLM_TEMPERATURE_*')
assertOrderedThresholds(SLO_COMPLIANCE_DEGRADED_PERCENT, SLO_COMPLIANCE_HEALTHY_PERCENT, 'VITE_SLM_SLO_*')
assertOrderedThresholds(NPU_SPREAD_MODERATE_PERCENT, NPU_SPREAD_HIGH_PERCENT, 'VITE_SLM_NPU_SPREAD_*')
assertOrderedThresholds(QUEUE_SHARE_WARN_PERCENT, QUEUE_SHARE_CRITICAL_PERCENT, 'VITE_SLM_QUEUE_SHARE_*')

/** Largest delay a browser timer honours (signed 32-bit); a bigger one wraps and fires at once. */
export const MAX_TIMER_DELAY_MS = 2_147_483_647

/** A poll interval from the env, falling back to the default when above the timer maximum. */
function pollMs(key: string, fallback: number): number {
  const value = getEnvPositiveInt(env, key, fallback)
  return value > MAX_TIMER_DELAY_MS ? fallback : value
}

/** Fleet metrics, system monitor, alerts and metrics-details refresh. */
export const MONITORING_POLL_INTERVAL_MS = pollMs('VITE_SLM_MONITORING_POLL_MS', 30_000)
/** Install-metrics refresh. */
export const INSTALL_METRICS_POLL_INTERVAL_MS = pollMs('VITE_SLM_INSTALL_METRICS_POLL_MS', 15_000)
/** Live log tail refresh. */
export const LOG_POLL_INTERVAL_MS = pollMs('VITE_SLM_LOG_POLL_MS', 5_000)

/** Error-monitor refresh: slower than the live figures, it reads a history. */
export const ERROR_LIST_POLL_INTERVAL_MS = pollMs('VITE_SLM_ERROR_LIST_POLL_MS', 60_000)
/** NPU worker figures. */
export const NPU_POLL_INTERVAL_MS = pollMs('VITE_SLM_NPU_POLL_MS', 5_000)
/** NPU load-balancing page. */
export const LOAD_BALANCING_POLL_INTERVAL_MS = pollMs('VITE_SLM_LOAD_BALANCING_POLL_MS', 10_000)
/** A node's service list. */
export const NODE_SERVICES_POLL_INTERVAL_MS = pollMs('VITE_SLM_NODE_SERVICES_POLL_MS', 10_000)
/** A node's lifecycle events. */
export const NODE_EVENTS_POLL_INTERVAL_MS = pollMs('VITE_SLM_NODE_EVENTS_POLL_MS', 5_000)

/** The window of the error monitor's category and component shares. */
export const ERROR_BREAKDOWN_WINDOW_HOURS = 24
/** "Clear old" removes errors older than this. */
export const ERROR_CLEAR_AGE_DAYS = 7
/** Application log: how far back the form starts, and how far back the server reads (a week). */
export const APP_LOG_DEFAULT_WINDOW_HOURS = 1
export const APP_LOG_MAX_WINDOW_HOURS = 168
/** The window the trace list opens with. */
export const TRACE_DEFAULT_WINDOW_HOURS = 24
/**
 * The window a new SLO starts with. The server has the same default (`api/performance.py`) and is
 * its source; no endpoint sends it, and the form shows the number before the SLO exists.
 */
export const SLO_DEFAULT_WINDOW_DAYS = 30

export const ERROR_PAGE_SIZE = 20
/** Unresolved errors listed beside the table. */
export const ERROR_PREVIEW_COUNT = 5
export const FLEET_LOG_PAGE_SIZE = 200
export const APP_LOG_PAGE_SIZE = 100
export const TRACE_PAGE_SIZE = 50
export const NODE_SERVICES_PAGE_SIZE = 50
export const NODE_EVENTS_PAGE_SIZE = 50
export const RUM_EVENTS_PAGE_SIZE = 25
/** Lines of a service log asked for until the operator chooses another number. */
export const SERVICE_LOG_DEFAULT_LINES = 100

/** A text setting from the env, falling back to the default when unset or empty. */
function envText(key: string, fallback: string): string {
  return String(env[key] || fallback)
}

/** The Grafana tag every dashboard AutoBot provisions carries (#22158). */
export const GRAFANA_DASHBOARD_TAG = envText('VITE_SLM_GRAFANA_TAG', 'autobot')
/** The dashboard shown first; the first one Grafana lists when it has no such dashboard. */
export const GRAFANA_FIRST_DASHBOARD_UID = envText('VITE_SLM_GRAFANA_FIRST_DASHBOARD', 'autobot-system')
/** How an embedded dashboard opens: how far back it looks, how often it refreshes, how tall it is. */
export const GRAFANA_TIME_RANGE = envText('VITE_SLM_GRAFANA_TIME_RANGE', 'now-1h')
export const GRAFANA_REFRESH = envText('VITE_SLM_GRAFANA_REFRESH', '5s')
export const GRAFANA_HEIGHT_PX = getEnvPositiveInt(env, 'VITE_SLM_GRAFANA_HEIGHT_PX', 600)
/** How long Grafana may take to list its dashboards, and to show one, before the page says so. */
export const GRAFANA_TIMEOUT_MS = pollMs('VITE_SLM_GRAFANA_TIMEOUT_MS', 15_000)

export type UsageLevel = 'ok' | 'warn' | 'critical'

/** At or above the critical line is critical, at or above the warn line a warning. */
function levelAt(value: number, warn: number, critical: number): UsageLevel {
  if (value >= critical) return 'critical'
  return value >= warn ? 'warn' : 'ok'
}

/** One usage value, one level, on every screen. */
export const usageLevel = (value: number): UsageLevel => levelAt(value, USAGE_WARN_PERCENT, USAGE_CRITICAL_PERCENT)

export const errorRateLevel = (percent: number): UsageLevel =>
  levelAt(percent, ERROR_RATE_WARN_PERCENT, ERROR_RATE_CRITICAL_PERCENT)

export const latencyLevel = (ms: number): UsageLevel => levelAt(ms, LATENCY_WARN_MS, LATENCY_CRITICAL_MS)

export const temperatureLevel = (celsius: number): UsageLevel =>
  levelAt(celsius, TEMPERATURE_WARN_C, TEMPERATURE_CRITICAL_C)

/** The mean SLO compliance; here a higher figure is the better one. */
export function complianceLevel(percent: number): UsageLevel {
  if (percent >= SLO_COMPLIANCE_HEALTHY_PERCENT) return 'ok'
  return percent >= SLO_COMPLIANCE_DEGRADED_PERCENT ? 'warn' : 'critical'
}

/** One SLO against its own target. */
export function sloTargetLevel(compliance: number, target: number): UsageLevel {
  if (compliance >= target) return 'ok'
  return compliance >= target - SLO_AT_RISK_MARGIN_PERCENT ? 'warn' : 'critical'
}
