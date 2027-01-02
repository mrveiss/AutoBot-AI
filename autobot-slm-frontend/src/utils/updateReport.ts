// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Which run the update report on file belongs to (#23756). The report is read from the SLM's self-update log,
 * which an update that did not touch the SLM server leaves as the previous run wrote it.
 */
import type { UpdateAllJob } from '@/composables/useCodeSync'
import type { components } from '@/types/generated/api'

export type UpdateReport = components['schemas']['UpdateReport']

export type ReportView =
  | { kind: 'none' | 'unreadable' | 'noOwnRun' | 'unattributed' }
  | { kind: 'otherRun'; startedAt: string }
  | { kind: 'result' | 'lastRun'; report: UpdateReport }

export function jobEnded(job: UpdateAllJob | null): boolean {
  return !!job && job.status !== 'running' && job.status !== 'pending'
}

export function outcomeOf(report: UpdateReport): 'unfinished' | 'failed' | 'succeeded' {
  if (!report.finished) return 'unfinished'
  return report.failed_task || report.failed_hosts || report.unreachable_hosts ? 'failed' : 'succeeded'
}

/** A finished run that is not the shown job's, with something to tell. A clean one says nothing. */
function lastRun(report: UpdateReport | null): ReportView | null {
  if (!report?.finished) return null
  const leftUndone = report.warnings.length > 0 || outcomeOf(report) === 'failed'
  return leftUndone ? { kind: 'lastRun', report } : null
}

/** Did this job run the SLM server's own update? Only then is a report its own. */
function ranSelfUpdate(job: UpdateAllJob): boolean {
  const status = job.stages.find((stage) => stage.name === 'slm_self_update')?.status
  return status === 'success' || status === 'failed' || status === 'running'
}

/** The SLM server needed no update and no other run left anything undone: there is nothing to report. */
function nothingToTell(job: UpdateAllJob): boolean {
  const current = job.stages.some((stage) => stage.name === 'slm_self_update' && stage.status === 'current')
  return current && !job.stages.some((stage) => stage.warnings?.length)
}

function startedAfterJob(job: UpdateAllJob, report: UpdateReport | null): boolean {
  if (!report?.run_started_at || !job.completed_at) return false
  return Date.parse(report.run_started_at) > Date.parse(job.completed_at)
}

function viewForEndedJob(job: UpdateAllJob, report: UpdateReport | null, readFailed: boolean): ReportView {
  const later = startedAfterJob(job, report) ? lastRun(report) : null
  if (later) return later
  if (!ranSelfUpdate(job)) return { kind: nothingToTell(job) ? 'none' : 'noOwnRun' }
  if (readFailed) return { kind: 'unreadable' }
  if (!report) return { kind: 'none' } // not asked yet
  if (!report.log_present) return { kind: 'unreadable' }
  const startedAt = report.run_started_at
  // Without both ends of the job and a start that reads as a time, nothing says the report is this job's.
  const times = [startedAt, job.created_at, job.completed_at].map((time) => Date.parse(time ?? ''))
  if (!startedAt || times.some(Number.isNaN)) return { kind: 'unattributed' }
  if (Date.parse(startedAt) < Date.parse(job.created_at) || startedAfterJob(job, report)) {
    return { kind: 'otherRun', startedAt }
  }
  return { kind: 'result', report }
}

export function viewOfReport(job: UpdateAllJob | null, report: UpdateReport | null, readFailed: boolean): ReportView {
  if (job) return jobEnded(job) ? viewForEndedJob(job, report, readFailed) : { kind: 'none' }
  if (readFailed || report?.log_unreadable) return { kind: 'unreadable' }
  return lastRun(report) ?? { kind: 'none' }
}
