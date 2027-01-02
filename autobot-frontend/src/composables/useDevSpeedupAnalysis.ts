// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The folder analyses of the Dev Tools page (#20973): one folder, one analysis, one run at a time.
 * Every answer is reduced to one report shape, so the page shows them all the same way.
 */

import { getCurrentScope, onScopeDispose, ref, shallowRef } from 'vue'
import { httpErrorText, isHttpError, RequestTimeoutError, useLatestRequest } from '@autobot/ui'
import i18n from '@/i18n'
import ApiClient from '@/utils/ApiClient'
import appConfig from '@/config/AppConfig.js'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useDevSpeedupAnalysis')

export const ANALYSIS_KINDS = ['patterns', 'dead-code', 'quality', 'imports', 'duplicates'] as const
export type AnalysisKind = (typeof ANALYSIS_KINDS)[number]

/** How long the page waits for one analysis, in ms. */
export const ANALYSIS_TIMEOUT_MS: number = appConfig.getTimeout('knowledge')

/** What a proxy answers when it gives up before the server has finished. */
const GATEWAY_TIMEOUTS = [408, 504]

export interface FindingRow {
  /** `path:line`, the path as the server sends it. */
  locations: string[]
  /** The server's own name for the finding (English); empty for a duplicate block. */
  title: string
  note?: string
  excerpt?: string
  /** Set for a duplicate block: its length, and how many places hold it. */
  blockLines?: number
  places?: number
}

export interface NamedCount {
  name: string
  count: number
  capped: boolean
}

/** What the server looked at. `removed` files were deleted in the meantime and do not make counts floors. */
export interface FileCounts {
  seen: number
  read: number
  not_read: number
  removed: number
  failed_to_index: number
  left_out_large: number
}

export interface AnalysisReport {
  /** All findings the server counted; it may send fewer rows than this. */
  total: number
  /** The server stopped at a limit, so every count here is a floor. */
  capped: boolean
  /** Some files were not looked at, so every count here is a floor as well. */
  incomplete: boolean
  files: FileCounts
  rows: FindingRow[]
  /** Counts per pattern, or per imported module. */
  counts: NamedCount[]
  /** Set when `counts` are the most used modules (the server sends the top 10), which needs saying. */
  countsAreModules?: boolean
}

/** A count, said as a floor when the server stopped at a limit or did not look at every file. */
export function atLeast(report: AnalysisReport, count: number, capped: boolean): string {
  return capped || report.incomplete ? i18n.global.t('views.devSpeedup.analysis.atLeast', { count }) : String(count)
}

/** What to say, as a message key, when there is no finding to list; null when there are findings. */
export function emptyOutcome(report: AnalysisReport): 'nothingRead' | 'nothingFoundPartial' | 'nothingFound' | null {
  if (report.total) return null
  if (!report.files.read) return 'nothingRead'
  return report.incomplete ? 'nothingFoundPartial' : 'nothingFound'
}

export type AnalysisState =
  | { status: 'idle' | 'running' | 'cancelled' | 'timeout' }
  | { status: 'refused' | 'failed'; message: string }
  | { status: 'done'; report: AnalysisReport }

interface Looked {
  files: FileCounts
}
interface PatternResults extends Looked {
  patterns: { pattern_type: string; occurrences: [string, number][]; total_occurrences: number; suggestion: string; capped?: boolean }[]
  capped?: boolean
}
interface DeadCodeResults extends Looked {
  potential_dead_code: { type: string; file: string; line: number; content: string; suggestion: string }[]
  total_issues: number
  capped?: boolean
}
interface QualityResults extends Looked {
  quality_issues: { issue_type: string; file_path: string; line_number: number; description: string; suggestion: string }[]
  total_issues: number
  capped?: boolean
}
interface ImportResults extends Looked {
  most_used_modules: [string, number][]
  potential_unused_imports: { file: string; line: number; import: string }[]
  total_potential_unused_imports: number
  capped?: boolean
}
interface DuplicateBlock {
  content_preview: string
  /** At most 20 places; `total_places` is how many hold it, and `capped` that some are left off. */
  locations: [string, number][]
  total_places: number
  capped: boolean
  size_lines: number
}
interface DuplicateResults extends Looked {
  total_duplicates: number
  code_block_duplicates: DuplicateBlock[]
  function_duplicates: DuplicateBlock[]
}

const place = ([file, line]: [string, number]): string => `${file}:${line}`

/** The part of a report that says how much of the folder it covers. */
function coverage({ files }: Looked): Pick<AnalysisReport, 'files' | 'incomplete'> {
  return { files, incomplete: files.not_read + files.failed_to_index + files.left_out_large > 0 }
}

function patternReport(results: PatternResults): AnalysisReport {
  const { patterns } = results
  return {
    ...coverage(results),
    total: patterns.reduce((sum, p) => sum + p.total_occurrences, 0),
    capped: !!results.capped,
    rows: patterns.flatMap((p) => p.occurrences.map((at) => ({ locations: [place(at)], title: p.pattern_type, note: p.suggestion }))),
    counts: patterns.map((p) => ({ name: p.pattern_type, count: p.total_occurrences, capped: !!p.capped })),
  }
}

function deadCodeReport(results: DeadCodeResults): AnalysisReport {
  const rows = results.potential_dead_code.map((f) => ({
    locations: [place([f.file, f.line])],
    title: f.type,
    note: f.suggestion,
    excerpt: f.content,
  }))
  return { ...coverage(results), total: results.total_issues, capped: !!results.capped, rows, counts: [] }
}

function qualityReport(results: QualityResults): AnalysisReport {
  const rows = results.quality_issues.map((q) => ({
    locations: [place([q.file_path, q.line_number])],
    title: q.issue_type,
    note: `${q.description}. ${q.suggestion}`,
  }))
  return { ...coverage(results), total: results.total_issues, capped: !!results.capped, rows, counts: [] }
}

function importReport(results: ImportResults): AnalysisReport {
  const capped = !!results.capped
  return {
    ...coverage(results),
    total: results.total_potential_unused_imports,
    capped,
    rows: results.potential_unused_imports.map((u) => ({ locations: [place([u.file, u.line])], title: '', excerpt: u.import })),
    counts: results.most_used_modules.map(([name, count]) => ({ name, count, capped })),
    countsAreModules: true,
  }
}

function duplicateReport(results: DuplicateResults): AnalysisReport {
  const rows = [...results.function_duplicates, ...results.code_block_duplicates].map((d) => ({
    locations: d.locations.map(place),
    title: '',
    excerpt: d.content_preview,
    blockLines: d.size_lines,
    places: d.total_places,
  }))
  // The server's `capped` here means shortened lists only: the total stays exact.
  return { ...coverage(results), total: results.total_duplicates, capped: false, rows, counts: [] }
}

interface Answer<T> {
  results: T
}
type RequestOptions = { signal: AbortSignal; timeout: number; maxRetries: number }

/** The routes answer `{ results }` without the documented envelope. */
const results = <T>(answer: unknown): T => (answer as Answer<T>).results

/** One entry per route; each address is written out where it is requested. */
const RUNNERS: Record<AnalysisKind, (folder: string, options: RequestOptions) => Promise<AnalysisReport>> = {
  patterns: async (folder, options) =>
    patternReport(results<PatternResults>(await ApiClient.call('get', '/api/dev-speedup/patterns', { query: { path: folder }, ...options }))),
  'dead-code': async (folder, options) =>
    deadCodeReport(results<DeadCodeResults>(await ApiClient.call('get', '/api/dev-speedup/dead-code', { query: { path: folder }, ...options }))),
  quality: async (folder, options) =>
    qualityReport(results<QualityResults>(await ApiClient.call('get', '/api/dev-speedup/quality', { query: { path: folder }, ...options }))),
  imports: async (folder, options) =>
    importReport(results<ImportResults>(await ApiClient.call('get', '/api/dev-speedup/imports', { query: { path: folder }, ...options }))),
  duplicates: async (folder, options) =>
    duplicateReport(results<DuplicateResults>(await ApiClient.call('get', '/api/dev-speedup/duplicates', { query: { path: folder }, ...options }))),
}

/** No answer came in time, from the page's own limit or a proxy's. */
export function isTimeout(err: unknown): boolean {
  return err instanceof RequestTimeoutError || (isHttpError(err) && GATEWAY_TIMEOUTS.includes(err.status))
}

function failureState(err: unknown): AnalysisState {
  if (isTimeout(err)) {
    return { status: 'timeout' }
  }
  if (isHttpError(err) && err.status === 403) {
    return { status: 'refused', message: i18n.global.t('views.devSpeedup.adminRequired') }
  }
  const message = httpErrorText(err, i18n.global.t('views.devSpeedup.status.failedFallback'))
  return { status: isHttpError(err) && err.status === 400 ? 'refused' : 'failed', message }
}

export function useDevSpeedupAnalysis() {
  const state = shallowRef<AnalysisState>({ status: 'idle' })
  const latest = useLatestRequest()
  const controller = ref<AbortController | null>(null)

  /** Drop the shown answer and any request in flight; a late answer is ignored. */
  function reset(next: 'idle' | 'cancelled' = 'idle'): void {
    latest.invalidate()
    controller.value?.abort()
    controller.value = null
    state.value = { status: next }
  }

  /** Stop waiting. The server is not told and may go on working. */
  const cancel = (): void => reset('cancelled')

  async function run(kind: AnalysisKind, folder: string): Promise<void> {
    reset()
    const token = latest.begin()
    const abort = new AbortController()
    controller.value = abort
    state.value = { status: 'running' }
    // One attempt: a retry would start the same long analysis again beside the first.
    const options = { signal: abort.signal, timeout: ANALYSIS_TIMEOUT_MS, maxRetries: 1 }
    try {
      const report = await RUNNERS[kind](folder, options)
      if (latest.isCurrent(token)) state.value = { status: 'done', report }
    } catch (err) {
      if (!latest.isCurrent(token)) return
      logger.error('Analysis failed:', err)
      state.value = failureState(err)
    }
  }

  if (getCurrentScope()) onScopeDispose(() => reset())

  return { state, run, cancel, reset }
}
