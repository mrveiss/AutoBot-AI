// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** How the pattern analysis panel writes a snippet, a place and the class of a complexity metric. */
import type { CodeLocation } from '@/composables/usePatternAnalysis'

export const truncateCode = (code: string, maxLength: number = 100): string => {
  if (!code) return ''
  return code.length > maxLength ? code.substring(0, maxLength) + '...' : code
}

export const formatLocation = (loc: CodeLocation | null | undefined): string => {
  if (!loc) return 'N/A'
  let result = `${loc.file_path}:${loc.start_line}`
  if (loc.function_name) result += ` (${loc.function_name})`
  return result
}

export const getMetricClass = (value: number, type: string): string => {
  if (type === 'cc') {
    if (value <= 5) return 'metric-good'
    if (value <= 10) return 'metric-moderate'
    if (value <= 20) return 'metric-warning'
    return 'metric-critical'
  }
  if (type === 'cognitive') {
    if (value <= 10) return 'metric-good'
    if (value <= 20) return 'metric-moderate'
    if (value <= 40) return 'metric-warning'
    return 'metric-critical'
  }
  if (type === 'mi') {
    if (value >= 80) return 'metric-good'
    if (value >= 65) return 'metric-moderate'
    if (value >= 50) return 'metric-warning'
    return 'metric-critical'
  }
  return ''
}
