// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** What a pattern analysis says about steps it left out, and why a run ended, as sentences (#24636). */

import i18n from '@/i18n'
import type { GenericPattern, RefactoringSuggestion } from '@/composables/usePatternAnalysis'
import { keptProblemText, type ResultTime } from '@/composables/analytics/resultTimes'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('patternRunNotes')

export interface SkippedStep {
  step: string
  reason_code: string
  limit_seconds?: number | null
  /** Only for `batches`. */
  files?: number | null
}

/** The part of a report that names the steps left out; absent means nothing to say. */
export interface WithSkippedSteps {
  skipped_steps?: SkippedStep[]
}

export interface FailedRun {
  error?: string | null
  error_code?: string | null
  error_step?: string | null
  error_limit_seconds?: number | null
}

const KEY = 'analytics.patterns.run'

const STEP_DOING = new Map(
  ['batches', 'clone_detection', 'near_miss_detection', 'storing_patterns', 'starting', 'scanning_files', 'finalizing'].map(
    (step) => [step, `${KEY}.doing.${step}`],
  ),
)

/** A limit in minutes when it is whole minutes, else in seconds. */
function limitText(seconds: number): string {
  const minutes = seconds % 60 === 0
  const count = minutes ? seconds / 60 : seconds
  return i18n.global.t(`${KEY}.${minutes ? 'minutes' : 'seconds'}`, { count }, count)
}

function reasonText({ reason_code: reason, limit_seconds: limit }: SkippedStep): string | null {
  switch (reason) {
    case 'time_limit':
      return typeof limit === 'number' ? i18n.global.t(`${KEY}.why.time_limit`, { limit: limitText(limit) }) : null
    case 'no_time_left':
    case 'failed':
    case 'unavailable':
    case 'search_unavailable':
      return i18n.global.t(`${KEY}.why.${reason}`)
    default:
      return null
  }
}

function missingText(step: string, files: number): string | null {
  switch (step) {
    case 'batches':
      return files ? i18n.global.t(`${KEY}.missing.files`, { count: files }, files) : i18n.global.t(`${KEY}.missing.someFiles`)
    case 'clone_detection':
    case 'near_miss_detection':
    case 'storing_patterns':
      return i18n.global.t(`${KEY}.missing.${step}`)
    default:
      return null
  }
}

function sentence(entry: SkippedStep, files: number): string {
  const what = missingText(entry.step, files)
  const why = reasonText(entry)
  return what && why ? i18n.global.t(`${KEY}.skipped`, { what, why }) : i18n.global.t(`${KEY}.skippedUnknown`)
}

/** One sentence per step left out, in the order reported; all `batches` entries are one. */
export function skippedStepSentences(steps: SkippedStep[] | null | undefined): string[] {
  if (!Array.isArray(steps)) return []
  const files = steps.filter((e) => e.step === 'batches').reduce((sum, e) => sum + (e.files || 0), 0)
  const firstBatch = steps.findIndex((e) => e.step === 'batches')
  const said = steps.filter((e, i) => e.step !== 'batches' || i === firstBatch)
  return said.map((entry) => sentence(entry, files))
}

/** Why a failed run ended: its time limit and step when it names them, else its own text. */
export function failedRunMessage(run: FailedRun, fallback: string): string {
  if (run.error_code !== 'analysis_time_limit' || typeof run.error_limit_seconds !== 'number') {
    return run.error || fallback
  }
  const limit = limitText(run.error_limit_seconds)
  const doing = STEP_DOING.get(run.error_step || '')
  return doing
    ? i18n.global.t(`${KEY}.stoppedDuring`, { limit, step: i18n.global.t(doing) })
    : i18n.global.t(`${KEY}.stopped`, { limit })
}

/** Normalize a streamed GenericPattern into the rendered suggestion shape (#9724). */
export function genericPatternToSuggestion(p: GenericPattern): RefactoringSuggestion {
  return {
    title: p.description,
    description: p.suggestion ?? p.description,
    pattern_type: p.pattern_type,
    severity: p.severity,
    affected_locations: p.locations ?? [],
    refactoring_type: p.pattern_type,
    suggested_name: '',
    code_template: '',
    estimated_loc_reduction: 0,
    estimated_complexity_reduction: 0,
    estimated_effort: 'unknown',
    confidence: p.confidence ?? 0,
    benefits: [],
  }
}

/** The kept full pattern run of a source, with the read's own answer; `time.error` says why none is shown. */
export async function keptPatternRun<T>(sourceId: string): Promise<{ answer?: unknown; report?: T; time?: ResultTime }> {
  try {
    const answer = await apiClient.call('get', '/api/analytics/codebase/last-results/{section}', {
      path: { section: 'pattern_summary' },
      query: { source_id: sourceId },
    })
    const full = answer.status === 'success' && !!answer.result && 'analysis_summary' in answer.result
    if (answer.status === 'too_large') return { answer, time: { error: keptProblemText('too_large') } }
    if (!full) return { answer }
    return { answer, report: answer.result as unknown as T, time: { completedAt: answer.completed_at, stale: answer.stale } }
  } catch (e: unknown) {
    logger.warn('The kept pattern run could not be read:', e)
    return { time: { error: keptProblemText('unreadable') } }
  }
}
