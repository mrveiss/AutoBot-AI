// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What the code quality page takes out of an answer, for the loaded answer and the live connection alike (#24631).
 * The live connection sends short forms: what one leaves out, or sends as null, stays as it is known.
 */

// Issue #6671: Backend returns _no_data_response with status:"no_data" when no
// scan has happened yet (analytics_quality.py:_no_data_response). The frontend
// must treat that as a distinct empty state — not silently fall back to zeros.
export type QualityStatus = 'ok' | 'no_data'

export interface QualityHealthScore {
  status: QualityStatus
  message?: string
  overall: number
  grade: string
  trend: number
  breakdown: Record<string, number>
  components: Record<string, number>
  recommendations: string[]
}

export interface QualityMetric {
  name: string
  category: string
  value: number
  grade: string
  trend: number
  weight: number
}

const NO_SCORE: QualityHealthScore = {
  status: 'ok',
  overall: 0,
  grade: 'C',
  trend: 0,
  breakdown: {},
  components: { code_quality: 0, security: 0, performance: 0 },
  recommendations: [],
}

export function readStatus(raw: Record<string, unknown>): QualityStatus {
  return raw.status === 'no_data' ? 'no_data' : 'ok'
}

export function readMessage(raw: Record<string, unknown>): string | undefined {
  return typeof raw.message === 'string' ? raw.message : undefined
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

const numberOr = (value: unknown, known: number): number => (typeof value === 'number' ? value : known)
const wordOr = (value: unknown, known: string): string => (typeof value === 'string' && value ? value : known)
/** The numbers of a record; a value of another kind is left out. */
const recordOr = (value: unknown, known: Record<string, number>): Record<string, number> =>
  isRecord(value)
    ? Object.fromEntries(Object.entries(value).filter((e): e is [string, number] => typeof e[1] === 'number'))
    : known
const linesOr = (value: unknown, known: string[]): string[] =>
  Array.isArray(value) ? value.filter((line): line is string => typeof line === 'string') : known

/** The score in *raw*; a part it does not hold is the one of *known*. */
export function readHealthScore(raw: Record<string, unknown>, known: QualityHealthScore = NO_SCORE): QualityHealthScore {
  return {
    status: readStatus(raw),
    message: readMessage(raw),
    overall: numberOr(raw.overall, known.overall),
    grade: wordOr(raw.grade, known.grade),
    trend: numberOr(raw.trend, known.trend),
    breakdown: recordOr(raw.breakdown, known.breakdown),
    components: recordOr(raw.components, known.components),
    recommendations: linesOr(raw.recommendations, known.recommendations),
  }
}

/** The known metric with what *raw* changes. Its name, category and weight are not the live connection's to change. */
export function readLiveMetric(raw: Record<string, unknown>, known: QualityMetric): QualityMetric {
  return {
    ...known,
    value: numberOr(raw.value, known.value),
    grade: wordOr(raw.grade, known.grade),
    trend: numberOr(raw.trend, known.trend),
  }
}
