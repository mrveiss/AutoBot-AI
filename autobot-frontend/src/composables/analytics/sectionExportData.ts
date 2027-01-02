// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What the Codebase Analytics sections that gained an export in #24514 write to their file: every row the page
 * holds, and where the server returned fewer than the run found, which list and by how much. Pure builders.
 */
import type { ChartData, DependencyGraph, ImportTreeNode, OrphanedFunction } from './analyticsTypes'
import { importTreeTotal } from './importTreeTotal'
import { OMITTED_FIELDS } from './resultExports'
import type { WithSkippedSteps } from './patternRunNotes'

/** A list of which the file holds `held` of the `found` rows. */
export interface Shortfall {
  list: string
  held: number
  found: number
}

export interface PageExport {
  shortfalls: Shortfall[]
  omitted_fields?: string[]
  [key: string]: unknown
}

/** What the pattern analysis section holds. */
export interface PatternResults {
  report: (WithSkippedSteps & {
    analysis_summary?: { total_patterns_found?: number }
    severity_distribution?: Record<string, number>
  }) | null
  duplicates: unknown[]
  regex: unknown[]
  complexity: unknown[]
  refactoring: unknown[]
}

function short(list: string, held: number, found: number | undefined): Shortfall[] {
  return found !== undefined && found > held ? [{ list, held, found }] : []
}

/** Code quoted from the scanned files can hold a credential, so no export carries it. */
const QUOTED_CODE = [...OMITTED_FIELDS, 'suggested_code', 'code_snippet', 'code']

/** Also quoted code in the pattern rows, and free-form data about them that the page does not show. */
const PATTERN_QUOTED_CODE = [...QUOTED_CODE, 'canonical_code', 'code_template', 'operations_replaced', 'metadata']

function withoutQuotedCode(value: unknown, omitted: string[] = QUOTED_CODE): unknown {
  if (Array.isArray(value)) return value.map((inner) => withoutQuotedCode(inner, omitted))
  if (!value || typeof value !== 'object') return value
  return Object.fromEntries(
    Object.entries(value)
      .filter(([key]) => !omitted.includes(key))
      .map(([key, inner]) => [key, withoutQuotedCode(inner, omitted)]),
  )
}

export function buildProblemAnalyticsExport(chart: ChartData | null, report: unknown): PageExport | null {
  if (!chart) return null
  const affected = chart.summary?.files_with_problems
  return {
    shortfalls: short('top_files', chart.top_files?.length ?? 0, affected),
    chart_data: chart,
    unified_report: report ? withoutQuotedCode(report) : null,
    omitted_fields: QUOTED_CODE,
  }
}

export function buildImportTreeExport(files: ImportTreeNode[] | null | undefined): PageExport | null {
  if (!files?.length) return null
  return { shortfalls: short('files', files.length, importTreeTotal(files)), files }
}

export function buildCallGraphExport(
  graph: (DependencyGraph & { nodes_total?: number; edges_total?: number }) | null,
  summary: Record<string, unknown> | null,
  orphaned: OrphanedFunction[],
): PageExport | null {
  const functions = graph?.nodes ?? []
  if (!functions.length && !orphaned.length) return null
  const unconnected = summary?.orphaned_functions as number | undefined
  return {
    shortfalls: [
      ...short('functions', functions.length, graph?.nodes_total),
      ...short('calls', graph?.edges?.length ?? 0, graph?.edges_total),
      ...short('orphaned_functions', orphaned.length, unconnected),
    ],
    summary,
    functions,
    calls: graph?.edges ?? [],
    orphaned_functions: orphaned,
  }
}

export function buildPatternExport(results: PatternResults | null): PageExport | null {
  if (!results) return null
  const { report, duplicates, regex, complexity, refactoring } = results
  const held = duplicates.length + regex.length + complexity.length
  return {
    shortfalls: short('patterns', held, report?.analysis_summary?.total_patterns_found),
    ...(report?.skipped_steps?.length ? { skipped_steps: report.skipped_steps } : {}),
    severity_distribution: report?.severity_distribution ?? {},
    ...(withoutQuotedCode(
      { summary: report?.analysis_summary ?? null, duplicates, regex, complexity, refactoring },
      PATTERN_QUOTED_CODE,
    ) as object),
    omitted_fields: PATTERN_QUOTED_CODE,
  }
}
