// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What the code intelligence, dependency, change impact and score sections of Codebase Analytics
 * export (#24509): the shapes and the pure builders. Every shape names the source and the time of the
 * run, and holds every row the page holds, not only the rows on screen.
 */
import type { DependencyGraph } from './analyticsTypes'
import type { ImpactResponse } from './useImpactAnalysis'
import type {
  CodeHealthScoreData,
  PerformanceFindingDetail,
  PerformanceScoreResult,
  RedisHealthResult,
  RedisOptimization,
  SecurityFindingDetail,
  SecurityScoreResult,
} from './codeIntelTypes'
import type { CodeHealthScore, CodeSuggestion, QualityScore } from '@/composables/useCodeIntelligence'

export type FindingsList = 'security' | 'performance' | 'redis'

export const FINDINGS_LIST_LABELS: Record<FindingsList, string> = {
  security: 'analytics.codebase.intelligence.securityFindings',
  performance: 'analytics.codebase.intelligence.performanceIssues',
  redis: 'analytics.codebase.intelligence.redisOptimizations',
}

export type AnyFinding = SecurityFindingDetail | PerformanceFindingDetail | RedisOptimization

/** What one findings run said about itself. */
export interface FindingsRunMeta {
  source_id?: string
  ran_at?: string
  /** How many findings the run says it found; the file holds `held` of them. */
  found?: number
  files_analyzed?: number
  /** The one file a "Scan File" run read; absent for a run over the whole source. */
  file?: string
  /** The last run of this list failed; `ran_at` and the rows are then those of an earlier one. */
  failed?: boolean
}

export interface FindingsRun extends FindingsRunMeta {
  list: FindingsList
  found: number
  held: number
  findings: AnyFinding[]
}

/**
 * Code quoted from the scanned files, which the page does not show and which can hold a credential, so no
 * export carries it. Each file that had such rows says so in `omitted_fields`.
 */
export const OMITTED_FIELDS = ['current_code', 'optimized_code', 'before', 'after']

function withoutCode<T extends object>(row: T): T {
  return Object.fromEntries(Object.entries(row).filter(([key]) => !OMITTED_FIELDS.includes(key))) as T
}

export interface CodeFindingsExport {
  source_id?: string
  source_name?: string
  omitted_fields: string[]
  lists: FindingsRun[]
}

/** The lists that have run: with their rows, or named as failed. `null` when no list has run. */
export function buildFindingsExport(
  runs: Partial<Record<FindingsList, FindingsRunMeta>>,
  rows: Record<FindingsList, AnyFinding[] | null>,
): CodeFindingsExport | null {
  const lists: FindingsRun[] = []
  for (const list of ['security', 'performance', 'redis'] as const) {
    const run = runs[list]
    const findings = rows[list]
    if (!run || (!findings && !run.failed)) continue
    const kept = (findings ?? []).map(withoutCode)
    lists.push({ ...run, list, found: run.found ?? kept.length, held: kept.length, findings: kept })
  }
  if (lists.length === 0) return null
  return { source_id: lists[0].source_id, omitted_fields: OMITTED_FIELDS, lists }
}

export type DependencyExport = DependencyGraph & {
  run?: { source_id?: string; ran_at?: string }
  source_name?: string
}

/**
 * The dependency result of a run or of the cached route, with its source and time. A finished live run
 * carries no time of its own, so the time it reached the page stands for it.
 */
export function readDependencyRun(raw: unknown, sourceId: string): DependencyExport | undefined {
  const body = raw as { status?: string; dependency_data?: DependencyGraph; completed_at?: string } | null
  if (body?.status !== 'success' || !body.dependency_data) return undefined
  return { ...body.dependency_data, run: { source_id: sourceId, ran_at: body.completed_at ?? new Date().toISOString() } }
}

export interface ImpactRun {
  node_id: string
  source_id: string
  source_name?: string
  ran_at: string
  result: ImpactResponse
}

/** The newest stored analyses the history panel lists; the route is asked for no more than this. */
export const ANALYSIS_HISTORY_LIMIT = 50

export interface StoredAnalyses {
  analyses: Array<{
    id: string
    filename?: string
    language?: string
    quality_score?: number
    timestamp?: string
    issues?: unknown[]
  }>
  trends: Array<{ date: string; quality_score: number; issues_count: number }>
}

export interface IntelligenceScoresExport {
  source_id?: string
  source_name?: string
  security: SecurityScoreResult | null
  performance: PerformanceScoreResult | null
  redis: RedisHealthResult | null
  health: CodeHealthScore | null
  quality: QualityScore | null
  code_health: CodeHealthScoreData | null
  suggestions: CodeSuggestion[]
  history: Array<Record<string, unknown>>
  /** True when the history list is as long as the route gives, so older analyses may be missing. */
  history_limited: boolean
  trends: StoredAnalyses['trends']
  findings: FindingsRun[]
  /** What the section can show and this file does not hold, as `SCORE_PARTS` names. */
  not_included: string[]
  omitted_fields: string[]
}

type ScoreParts = Omit<
  IntelligenceScoresExport,
  'history' | 'history_limited' | 'trends' | 'source_name' | 'not_included' | 'omitted_fields'
>

function notIncluded(parts: ScoreParts, stored: StoredAnalyses | null): string[] {
  const cards = ['security', 'performance', 'redis', 'health', 'quality'] as const
  const lists = ['security', 'performance', 'redis'] as const
  return [
    ...cards.filter((card) => !parts[card]).map((card) => `score:${card}`),
    ...lists.filter((list) => !parts.findings.some((run) => run.list === list)).map((list) => `findings:${list}`),
    // the comparison of two files lives in the history panel only
    stored ? 'comparison' : 'history',
  ]
}

/** `null` when the section shows nothing at all. */
export function buildScoresExport(parts: ScoreParts, stored: StoredAnalyses | null): IntelligenceScoresExport | null {
  const history = (stored?.analyses ?? []).map(({ issues, id, filename, language, quality_score, timestamp }) => ({
    id, filename, language, quality_score, timestamp, issues: issues?.length,
  }))
  const shown = [parts.security, parts.performance, parts.redis, parts.health, parts.quality, parts.code_health]
  if (!shown.some(Boolean) && !parts.suggestions.length && !history.length && !parts.findings.length) return null
  return {
    ...parts,
    suggestions: parts.suggestions.map(withoutCode),
    not_included: notIncluded(parts, stored),
    omitted_fields: OMITTED_FIELDS,
    history,
    history_limited: history.length >= ANALYSIS_HISTORY_LIMIT,
    trends: stored?.trends ?? [],
  }
}
