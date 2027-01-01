// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The one set of SLM monitoring thresholds and poll intervals (#22161).
 *
 * Every monitoring view colours a usage percentage and refreshes on a timer. They used to carry
 * their own literals (CPU was 90/70 on four screens and 80/60 on the admin tab, so one value
 * showed two colours). Each value is a build-time `VITE_*` setting: Vite inlines it when the
 * frontend is built, so retuning one means rebuilding and republishing the frontend.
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

/** A lower line at or above its upper line makes the middle band empty; refuse it at load. */
export function assertOrderedThresholds(lower: number, upper: number, label: string): void {
  if (lower >= upper) {
    throw new Error(`${label}: lower threshold (${lower}) must be below upper threshold (${upper})`)
  }
}

assertOrderedThresholds(USAGE_WARN_PERCENT, USAGE_CRITICAL_PERCENT, 'VITE_SLM_USAGE_WARN_PERCENT / VITE_SLM_USAGE_CRITICAL_PERCENT')
assertOrderedThresholds(FLEET_DEGRADED_PERCENT, FLEET_HEALTHY_PERCENT, 'VITE_SLM_FLEET_DEGRADED_PERCENT / VITE_SLM_FLEET_HEALTHY_PERCENT')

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

/** One usage value, one level, on every screen. */
export function usageLevel(value: number): UsageLevel {
  if (value >= USAGE_CRITICAL_PERCENT) return 'critical'
  if (value >= USAGE_WARN_PERCENT) return 'warn'
  return 'ok'
}
