// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The single source for SLM monitoring thresholds and poll intervals (#22161): one usage
// value gets one level, and no monitoring screen carries its own literal again.

import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect } from 'vitest'
import {
  USAGE_CRITICAL_PERCENT,
  USAGE_WARN_PERCENT,
  MONITORING_POLL_INTERVAL_MS,
  usageLevel,
  assertOrderedThresholds,
} from '../monitoring'

const SRC = resolve(__dirname, '../..')
const read = (rel: string) => readFileSync(resolve(SRC, rel), 'utf-8')

describe('usageLevel', () => {
  it('gives one value one level around the configured lines', () => {
    expect(usageLevel(USAGE_WARN_PERCENT - 1)).toBe('ok')
    expect(usageLevel(USAGE_WARN_PERCENT)).toBe('warn')
    expect(usageLevel(USAGE_CRITICAL_PERCENT - 1)).toBe('warn')
    expect(usageLevel(USAGE_CRITICAL_PERCENT)).toBe('critical')
  })

  it('keeps warn below critical', () => {
    expect(USAGE_WARN_PERCENT).toBeLessThan(USAGE_CRITICAL_PERCENT)
  })
})

describe('assertOrderedThresholds', () => {
  it('accepts a lower line below the upper line', () => {
    expect(() => assertOrderedThresholds(70, 90, 'usage')).not.toThrow()
  })

  it('throws when the lower line equals or exceeds the upper line', () => {
    expect(() => assertOrderedThresholds(90, 90, 'usage')).toThrow(/usage/)
    expect(() => assertOrderedThresholds(95, 90, 'usage')).toThrow(/must be below/)
  })
})

describe('monitoring views read the single source', () => {
  const USAGE_VIEWS = [
    'views/monitoring/SystemMonitor.vue',
    'components/monitoring/NodeMetricsGrid.vue',
    'components/monitoring/FleetMetricsCard.vue',
    'components/monitoring/NodeGpuSummary.vue',
    'views/monitoring/admin/AdminMonitoringView.vue',
  ]
  it.each(USAGE_VIEWS)('%s uses usageLevel and holds no percentage literal', (rel) => {
    const src = read(rel)
    expect(src).toContain("from '@/constants/monitoring'")
    expect(src).not.toMatch(/(?:value|_percent(?: \?\? 0\))?|pct) >=? ?(?:60|70|80|90)\b/)
  })

  const POLL_FILES = [
    'views/monitoring/SystemMonitor.vue',
    'composables/useFleetMetrics.ts',
    'views/monitoring/MetricsDetailsView.vue',
    'views/monitoring/AlertsMonitor.vue',
    'views/monitoring/InstallMetrics.vue',
    'views/monitoring/LogViewer.vue',
    'views/monitoring/admin/AdminMonitoringView.vue',
  ]
  it.each(POLL_FILES)('%s takes its interval from constants/monitoring', (rel) => {
    const src = read(rel)
    expect(src).toMatch(/(?:MONITORING|INSTALL_METRICS|LOG)_POLL_INTERVAL_MS/)
    expect(src).not.toMatch(/\b(?:30000|15000|5000)\b/)
  })

  it('polls at a positive interval', () => {
    expect(MONITORING_POLL_INTERVAL_MS).toBeGreaterThan(0)
  })
})
