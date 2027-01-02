// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What the code intelligence, dependency, change impact and score sections (#24509), and the overview,
 * pattern, import tree and call graph views (#24514), of Codebase Analytics export: the shapes and the pure builders. Every shape names the source and the time of the
 * run, and holds every row the page holds, not only the rows on screen.
 */
import type { DependencyGraph, ImportTreeNode, OrphanedFunction } from './analyticsTypes'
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

export type AnyFinding = SecurityFindingDetail | PerformanceFindingDetail | RedisOptimization

/** What one findings run said about itself. */
export interface FindingsRunMeta {
  source_id?: string
  ran_at?: string
  /** How many findings the run says it found; the file holds `held` of them. */
  found?: number
  files_analyzed?: number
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

function withoutCode<T extends object>(row: T, omitted: string[] = OMITTED_FIELDS): T {
  return Object.fromEntries(Object.entries(row).filter(([key]) => !omitted.includes(key))) as T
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
    const kept = (findings ?? []).map((row) => withoutCode(row))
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
    suggestions: parts.suggestions.map((row) => withoutCode(row)),
    not_included: notIncluded(parts, stored),
    omitted_fields: OMITTED_FIELDS,
    history,
    history_limited: history.length >= ANALYSIS_HISTORY_LIMIT,
    trends: stored?.trends ?? [],
  }
}

/** Every export names the source its rows were read for. */
interface Sourced {
  source_id?: string
  source_name?: string
}

/** The four overview cards; a card that holds nothing is `null`. */
export interface OverviewCards {
  system: object | null
  communication: object | null
  quality: object | null
  performance: object | null
}

export type OverviewExport = Sourced & OverviewCards

/** `null` when no card holds anything. */
export function buildOverviewExport(cards: OverviewCards, sourceId?: string): OverviewExport | null {
  return Object.values(cards).some(Boolean) ? { source_id: sourceId, ...cards } : null
}

export type ImportTreeExport = Sourced & { held: number; found: number; files: ImportTreeNode[] }

/** `found` is how many files the server said there are; it lists only the most connected. */
export function buildImportTreeExport(
  files: ImportTreeNode[] | null | undefined,
  found: number,
  sourceId?: string,
): ImportTreeExport | null {
  return files?.length ? { source_id: sourceId, held: files.length, found, files } : null
}

export interface CallEdge {
  from: string
  to: string
  to_name?: string
  line?: number
  resolved?: boolean
}

interface CallCounts {
  functions: number
  calls: number
  orphaned: number
}

export type CallGraphExport = Sourced & {
  held: CallCounts
  found: CallCounts
  files_scanned?: number
  files_total?: number
  functions: Array<Partial<OrphanedFunction>>
  calls: CallEdge[]
  orphaned: OrphanedFunction[]
}

/** The totals are the server's, which lists no more than a part of a large graph. */
export function buildCallGraphExport(
  graph: object,
  orphaned: OrphanedFunction[],
  summary: Record<string, unknown> | null,
  sourceId?: string,
): CallGraphExport | null {
  const raw = graph as { nodes?: unknown[]; edges?: unknown[]; nodes_total?: number; edges_total?: number }
  const functions = (raw.nodes ?? []) as CallGraphExport['functions']
  const calls = (raw.edges ?? []) as CallEdge[]
  if (!functions.length && !orphaned.length) return null
  const held = { functions: functions.length, calls: calls.length, orphaned: orphaned.length }
  const found = {
    functions: raw.nodes_total ?? held.functions,
    calls: raw.edges_total ?? held.calls,
    orphaned: (summary?.orphaned_functions as number | undefined) ?? held.orphaned,
  }
  const scope = summary as { files_scanned?: number; files_total?: number } | null
  return {
    source_id: sourceId, held, found, files_scanned: scope?.files_scanned, files_total: scope?.files_total,
    functions, calls, orphaned,
  }
}

/** Quoted code in the pattern rows, and free-form data about them the page does not show. */
export const PATTERN_OMITTED_FIELDS = [
  ...OMITTED_FIELDS, 'canonical_code', 'code_template', 'operations_replaced', 'metadata',
]

export interface PatternLists {
  duplicates: object[]
  regex: object[]
  complexity: object[]
  refactoring: object[]
}

export type PatternsExport = Sourced &
  PatternLists & {
    omitted_fields: string[]
    /** Patterns the run says it found; the duplicate, regex and complexity lists hold `held` of them. */
    found: number
    held: number
    files_analyzed?: number
    severity_distribution: Record<string, number>
  }

/** `null` before any result. */
export function buildPatternsExport(
  report: {
    analysis_summary?: { total_patterns_found?: number; files_analyzed?: number }
    severity_distribution?: Record<string, number>
  } | null,
  lists: PatternLists,
): PatternsExport | null {
  if (!report) return null
  const clean = (rows: object[]) => rows.map((row) => withoutCode(row, PATTERN_OMITTED_FIELDS))
  const held = lists.duplicates.length + lists.regex.length + lists.complexity.length
  return {
    omitted_fields: PATTERN_OMITTED_FIELDS,
    found: report.analysis_summary?.total_patterns_found ?? held,
    held,
    files_analyzed: report.analysis_summary?.files_analyzed,
    severity_distribution: report.severity_distribution ?? {},
    duplicates: clean(lists.duplicates),
    regex: clean(lists.regex),
    complexity: clean(lists.complexity),
    refactoring: clean(lists.refactoring),
  }
}
