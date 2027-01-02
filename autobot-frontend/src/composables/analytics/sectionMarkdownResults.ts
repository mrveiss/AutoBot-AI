// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Markdown for the code intelligence findings, dependency, change impact and score exports (#24509), and
 * for the overview, pattern, import tree and call graph exports (#24514).
 * Rows are collected in arrays and joined once, so that thousands of findings are written in one pass.
 */
import { ownValue } from '@autobot/ui'
import i18n from '@/i18n'
import type {
  AnyFinding,
  CallGraphExport,
  CodeFindingsExport,
  DependencyExport,
  FindingsList,
  FindingsRun,
  ImpactRun,
  ImportTreeExport,
  IntelligenceScoresExport,
  OverviewExport,
  PatternsExport,
} from './resultExports'

type Params = Record<string, string | number>

const t = (key: string, params: Params = {}): string => i18n.global.t(key, params)
const x = (key: string, params: Params = {}): string => t(`analytics.codebase.export.${key}`, params)

const SEVERITY_ORDER = ['critical', 'high', 'medium', 'low', 'info']

/** A value as one table cell: no character in it ends the cell, the line or starts a code span. */
function cell(value: unknown): string {
  if (value === undefined || value === null || value === '') return '-'
  return String(value)
    .replace(/\\/g, '\\\\')
    .replace(/\|/g, '\\|')
    .replace(/`/g, '\\`')
    .replace(/</g, '\\<')
    .replace(/\[/g, '\\[')
    .replace(/\]/g, '\\]')
    .replace(/\r\n|\r|\n/g, ' ')
}

function table(columns: string[], rows: unknown[][]): string {
  if (rows.length === 0) return ''
  const head = `| ${columns.join(' | ')} |\n|${columns.map(() => '---').join('|')}|\n`
  return head + rows.map((r) => `| ${r.map(cell).join(' | ')} |`).join('\n') + '\n\n'
}

function sourceLine(sourceId?: string, sourceName?: string): string {
  const source = sourceName && sourceId ? `${sourceName} (${sourceId})` : (sourceId || x('notReported'))
  return `- **${x('source')}:** ${cell(source)}\n`
}

const time = (ranAt: unknown): string => (typeof ranAt === 'string' && ranAt ? ranAt : x('notReported'))

function runLines(sourceId?: string, ranAt?: string, sourceName?: string): string {
  return `${sourceLine(sourceId, sourceName)}- **${x('ranAt')}:** ${cell(time(ranAt))}\n`
}

const LIST_LABEL: Record<FindingsList, string> = {
  security: 'analytics.codebase.intelligence.securityFindings',
  performance: 'analytics.codebase.intelligence.performanceIssues',
  redis: 'analytics.codebase.intelligence.redisOptimizations',
}

interface FindingRow {
  kind: string
  severity: string
  finding: AnyFinding
  functionName?: string
}

function toRow(finding: AnyFinding): FindingRow {
  const f = finding as Record<string, unknown> & { metrics?: Record<string, unknown> }
  const kind = f.vulnerability_type ?? f.issue_type ?? f.optimization_type ?? t('common.unknown')
  const functionName = f.function_name ?? f.metrics?.function_name
  return {
    kind: String(kind),
    severity: String(f.severity ?? '').toLowerCase() || t('common.unknown'),
    finding,
    functionName: functionName ? String(functionName) : undefined,
  }
}

const rank = (severity: string): number => {
  const at = SEVERITY_ORDER.indexOf(severity)
  return at < 0 ? SEVERITY_ORDER.length : at
}

/** Rows by kind and severity: the most severe first, then the largest group. */
function groupRows(findings: AnyFinding[]): FindingRow[][] {
  const groups = new Map<string, FindingRow[]>()
  for (const row of findings.map(toRow)) {
    const key = JSON.stringify([row.severity, row.kind])
    const group = groups.get(key)
    if (group) group.push(row)
    else groups.set(key, [row])
  }
  return [...groups.values()].sort((a, b) => rank(a[0].severity) - rank(b[0].severity) || b.length - a.length)
}

function findingLines(rows: FindingRow[]): string {
  const advice = (f: AnyFinding) => {
    const row = f as Record<string, unknown>
    return { recommendation: row.recommendation ?? row.suggestion, owasp: row.owasp_category }
  }
  const withFunction = rows.some((r) => r.functionName)
  const withOwasp = rows.some((r) => advice(r.finding).owasp)
  const columns = [
    x('file'),
    x('line'),
    ...(withFunction ? [x('function')] : []),
    t('analytics.findings.table.message'),
    t('analytics.findings.table.recommendation'),
    ...(withOwasp ? [t('analytics.findings.table.owasp')] : []),
  ]
  return table(
    columns,
    rows.map(({ finding, functionName }) => [
      finding.file_path,
      finding.line_start,
      ...(withFunction ? [functionName] : []),
      finding.description,
      advice(finding).recommendation,
      ...(withOwasp ? [advice(finding).owasp] : []),
    ]),
  )
}

function findingsListMd(run: FindingsRun): string {
  let md = `## ${t(LIST_LABEL[run.list])}\n\n${runLines(run.source_id, run.ran_at)}`
  if (run.files_analyzed !== undefined) md += `- **${x('filesAnalyzed')}:** ${run.files_analyzed}\n`
  if (run.failed) {
    md += `\n**${x('runFailed')}**\n\n`
    if (!run.ran_at) return md
    md += `${x('earlierRows', { time: run.ran_at })}\n`
  }
  md += `\n${x('held', { held: run.held, found: run.found })}\n\n`
  const groups = groupRows(run.findings)
  md += table(
    [t('analytics.findings.table.type'), t('analytics.findings.table.severity'), x('count')],
    groups.map((g) => [g[0].kind, g[0].severity, g.length]),
  )
  const sections = groups.map((g) => `### ${cell(g[0].kind)} - ${cell(g[0].severity)} (${g.length})\n\n${findingLines(g)}`)
  return md + sections.join('')
}

export function generateCodeFindingsMd(data: CodeFindingsExport): string {
  const head = data.source_name ? `${sourceLine(data.source_id, data.source_name)}\n` : ''
  return `${head}${x('snippetsLeftOut')}\n\n${data.lists.map(findingsListMd).join('')}`
}

function loopsMd(data: DependencyExport): string {
  const loops = (data.circular_dependencies ?? []) as unknown as Array<
    string[] | { modules?: string[]; severity?: string }
  >
  const found = data.summary?.circular_dependency_count ?? loops.length
  let md = `## ${t('analytics.codebase.dependencies.circularDependencies')} (${found})\n\n`
  md += `${x('held', { held: loops.length, found })}\n\n`
  if (data.summary?.circular_dependency_search_complete === false) {
    md += `${t('analytics.codebase.impact.partialTitle')}\n\n`
  }
  return md + table(
    [t('analytics.findings.table.severity'), x('modules')],
    loops.map((loop) => {
      const modules = Array.isArray(loop) ? loop : (loop.modules ?? [])
      return [Array.isArray(loop) ? undefined : loop.severity, modules.join(' ↔ ')]
    }),
  )
}

export function generateDependenciesMd(data: DependencyExport): string {
  const external = (data.external_dependencies ?? []) as unknown as Array<{ package: string; usage_count?: number }>
  const modules = (data.modules ?? []) as unknown as Array<{ path?: string; name?: string; imports?: unknown[] }>
  const relations = (data.import_relationships ?? []) as unknown as Array<{ source: string; target: string }>
  const summary = data.summary
  const held = (items: unknown[], found?: number) => `${x('held', { held: items.length, found: found ?? items.length })}\n\n`

  let md = `${runLines(data.run?.source_id, data.run?.ran_at, data.source_name)}\n`
  md += loopsMd(data)
  md += `## ${t('analytics.codebase.dependencies.externalPackages')}\n\n`
  md += held(external, summary?.external_dependency_count)
  md += table([x('package'), x('count')], external.map((d) => [d.package, d.usage_count]))
  md += `## ${t('analytics.codebase.dependencies.pythonModules')}\n\n${held(modules, summary?.total_modules)}`
  md += table([x('file'), x('imports')], modules.map((m) => [m.path ?? m.name, m.imports?.length]))
  md += `## ${t('analytics.codebase.dependencies.importRelationships')}\n\n`
  md += held(relations, summary?.total_import_relationships)
  md += table([x('file'), x('imports')], relations.map((r) => [r.source, r.target]))
  return md
}

export function generateImpactMd(run: ImpactRun): string {
  const r = run.result
  const impact = (key: string, params: Params = {}) => t(`analytics.codebase.impact.${key}`, params)
  const reached = r.reached ?? []
  const unresolved = r.unresolved_edge_count ?? 0
  const skipped = r.skipped_edges ?? []

  let md = `- **${impact('nodeIdLabel')}:** ${cell(run.node_id)}\n`
  md += `${runLines(run.source_id, run.ran_at, run.source_name)}\n`
  if (r.depth_capped) {
    md += `**${impact('partialTitle')}.** ${impact('partialDepth', {
      depth: r.max_depth ?? 0,
      frontier: r.depth_capped_frontier?.length ?? 0,
    })}\n\n`
  } else if (unresolved > 0) {
    md += `**${impact('partialTitle')}.** ${impact('partialUnresolved', { count: unresolved })}\n\n`
  }
  md += `- **${impact('edgesResolved')}:** ${r.resolved_edge_count ?? 0}\n`
  md += `- **${impact('edgesUnresolved')}:** ${unresolved}\n`
  md += `- **${impact('depth')}:** ${r.depth_reached ?? 0}/${r.max_depth ?? 0}\n\n`
  md += `## ${impact('callersHeading')} (${reached.length})\n\n`
  md += reached.length ? table([impact('callers')], reached.map((id) => [id])) : `${impact('noCallersBody')}\n\n`
  if (unresolved > 0) {
    md += `## ${impact('edgesUnresolved')}\n\n${x('held', { held: skipped.length, found: unresolved })}\n\n`
    md += table([impact('edgesUnresolved')], skipped.map((edge) => [JSON.stringify(edge)]))
  }
  return md
}

function scoreRows(data: IntelligenceScoresExport): unknown[][] {
  const intel = (key: string) => t(`analytics.codebase.intelligence.${key}`)
  const { security, performance, redis, health, quality, code_health: codeHealth } = data
  const rows: unknown[][] = []
  if (security) {
    rows.push([intel('security'), security.security_score, security.grade, security.total_findings,
      security.files_analyzed, time(security.ran_at)])
  }
  if (performance) {
    rows.push([intel('performanceLabel'), performance.performance_score, performance.grade,
      performance.total_issues, performance.files_analyzed, time(performance.ran_at)])
  }
  if (redis) {
    rows.push([intel('redisUsage'), redis.redis_health_score, redis.grade, redis.total_issues,
      redis.total_files, time(redis.ran_at)])
  }
  if (health) {
    const issues = Object.values(health.issues_count).reduce((sum, n) => sum + n, 0)
    rows.push([intel('healthScore'), health.health_score, undefined, issues, health.total_files, time(health.timestamp)])
  }
  if (quality) {
    rows.push([intel('qualityScore'), quality.overall_score, quality.grade, undefined, undefined, time(undefined)])
  }
  if (codeHealth) {
    rows.push([intel('codeSmellsTitle'), codeHealth.health_score, codeHealth.grade, codeHealth.total_issues,
      codeHealth.files_analyzed, time(codeHealth.timestamp)])
  }
  return rows
}

/** What the score cards show besides the score: status, counts, debt hours and the quality measures. */
function detailsMd(data: IntelligenceScoresExport): string {
  const intel = (key: string, params: Params = {}) => t(`analytics.codebase.intelligence.${key}`, params)
  const { security, performance, redis, health, quality } = data
  const rows: unknown[][] = []
  if (security) {
    rows.push([intel('security'), security.status_message])
    rows.push([intel('security'), intel('criticalCount', { count: security.critical_issues })])
    rows.push([intel('security'), intel('highCount', { count: security.high_issues })])
  }
  if (performance) rows.push([intel('performanceLabel'), performance.status_message])
  if (redis) rows.push([intel('redisUsage'), redis.status_message])
  if (health?.technical_debt_hours !== undefined) {
    rows.push([intel('healthScore'), intel('technicalDebtHours', { hours: health.technical_debt_hours })])
  }
  if (quality) {
    const measure = (key: string) => t(`analytics.evolution.metrics.${key}`)
    const values = quality.metrics
    rows.push(
      [intel('qualityScore'), `${measure('complexity')}: ${values.complexity}`],
      [intel('qualityScore'), `${measure('maintainability')}: ${values.maintainability}`],
      [intel('qualityScore'), `${measure('documentation')}: ${values.documentation}`],
      [intel('qualityScore'), `${intel('metricTesting')}: ${values.testing}`],
      [intel('qualityScore'), `${intel('security')}: ${values.security}`],
    )
    if (quality.trend) rows.push([intel('qualityScore'), quality.trend])
  }
  return table([x('score'), x('value')], rows.filter((row) => row[1]))
}

function notIncludedMd(parts: string[]): string {
  const intel = (key: string) => t(`analytics.codebase.intelligence.${key}`)
  const names: Record<string, () => string> = {
    'score:security': () => `${x('score')}: ${intel('security')}`,
    'score:performance': () => `${x('score')}: ${intel('performanceLabel')}`,
    'score:redis': () => `${x('score')}: ${intel('redisUsage')}`,
    'score:health': () => intel('healthScore'),
    'score:quality': () => intel('qualityScore'),
    'findings:security': () => intel('securityFindings'),
    'findings:performance': () => intel('performanceIssues'),
    'findings:redis': () => intel('redisOptimizations'),
    history: () => intel('analysisHistoryTitle'),
    comparison: () => intel('analysisCompareTitle'),
  }
  const lines = parts.map((part) => `- ${ownValue(names, part, () => part)()}`)
  return lines.length ? `## ${x('notIncluded')}\n\n${lines.join('\n')}\n\n` : ''
}

function breakdownMd(data: IntelligenceScoresExport): string {
  const sets: Array<[string, Record<string, number> | undefined]> = [
    [t('analytics.codebase.intelligence.security'), data.security?.severity_breakdown],
    ['OWASP', data.security?.owasp_breakdown],
    [t('analytics.codebase.intelligence.performanceLabel'), data.performance?.severity_breakdown],
    [t('analytics.codebase.intelligence.codeSmellsTitle'), data.code_health?.severity_breakdown],
  ]
  const rows = sets.flatMap(([name, counts]) => Object.entries(counts ?? {}).map(([k, n]) => [name, k, n]))
  return table([x('score'), t('analytics.findings.table.severity'), x('count')], rows)
}

export function generateScoresMd(data: IntelligenceScoresExport): string {
  const intel = (key: string, params: Params = {}) => t(`analytics.codebase.intelligence.${key}`, params)
  let md = `${sourceLine(data.source_id, data.source_name)}\n${x('snippetsLeftOut')}\n\n`
  md += table(
    [x('score'), x('value'), x('grade'), x('count'), x('filesAnalyzed'), x('ranAt')],
    scoreRows(data),
  )
  md += detailsMd(data) + breakdownMd(data) + notIncludedMd(data.not_included ?? [])
  if (data.suggestions.length) {
    md += `## ${intel('suggestionsTitle')} (${data.suggestions.length})\n\n`
    md += `- **${x('ranAt')}:** ${x('notReported')}\n\n`
    md += table(
      [t('analytics.findings.table.type'), t('analytics.findings.table.severity'), x('title'), t('analytics.findings.table.message'),
        t('analytics.codebase.shared.impact')],
      data.suggestions.map((s) => [s.type, s.priority, s.title, s.description, s.impact]),
    )
  }
  if (data.history.length) {
    md += `## ${intel('analysisHistoryTitle')} (${data.history.length})\n\n`
    if (data.history_limited) md += `${x('historyLimited', { count: data.history.length })}\n\n`
    md += table(
      [x('file'), x('value'), x('count'), x('ranAt')],
      data.history.map((h) => [h.filename, h.quality_score, h.issues, h.timestamp]),
    )
  }
  if (data.trends.length) {
    md += `## ${intel('analysisTrendsTitle')}\n\n`
    md += table(
      [intel('analysisTrendsDate'), intel('analysisTrendsQuality'), intel('analysisTrendsIssues')],
      data.trends.map((p) => [p.date, p.quality_score, p.issues_count]),
    )
  }
  return md + data.findings.map(findingsListMd).join('')
}

/** The cards as the page labels them: `[card, [field, label, unit]]`. */
const OVERVIEW_CARDS: Array<[keyof OverviewExport & string, string, Array<[string, string, string?]>]> = [
  ['system', 'overview', [
    ['api_requests_per_minute', 'apiRequestsPerMin'], ['average_response_time', 'avgResponseTime', 'ms'],
    ['active_connections', 'activeConnections'], ['system_health', 'systemHealth'],
  ]],
  ['communication', 'communication', [
    ['websocket_connections', 'websocketConnections'], ['api_call_frequency', 'apiCallFrequency', '/min'],
    ['data_transfer_rate', 'dataTransferRate', ' KB/s'], ['unique_endpoints', 'uniqueEndpoints'],
  ]],
  ['quality', 'quality', [
    ['overall_score', 'overallScore'], ['testability', 'testability'], ['code_duplicates', 'codeDuplicates'],
    ['technical_debt', 'technicalDebt', 'h'],
  ]],
  ['performance', 'performance', [
    ['efficiency_score', 'efficiency', '%'], ['memory_usage', 'memoryUsage', 'MB'], ['cpu_usage', 'cpuUsage', '%'],
    ['load_time', 'loadTime', 'ms'],
  ]],
]

export function generateOverviewMd(data: OverviewExport): string {
  let md = `${sourceLine(data.source_id, data.source_name)}\n`
  for (const [card, group, fields] of OVERVIEW_CARDS) {
    const values = data[card as 'system'] as Record<string, unknown> | null
    if (!values) continue
    const label = (key: string) => t(`analytics.codebase.${group}.${key}`)
    const shown = (field: string, unit = '') => {
      const value = values[field]
      return value === null || value === undefined ? t('analytics.codebase.quality.notAvailable') : `${value}${unit}`
    }
    md += `## ${label('title')}\n\n`
    md += table([x('title'), x('value')], fields.map(([field, key, unit]) => [label(key), shown(field, unit)]))
  }
  return md
}

const heldLine = (held: number, found: number): string => `${x('held', { held, found })}\n\n`

export function generateImportTreeMd(data: ImportTreeExport): string {
  const names = (entries: unknown): string =>
    ((entries ?? []) as Array<string | { module?: string; file?: string }>)
      .map((e) => (typeof e === 'string' ? e : (e.module ?? e.file)))
      .join(', ')
  const importers = (entries: unknown): string =>
    ((entries ?? []) as Array<{ file?: string }>).map((e) => e.file).join(', ')
  const rows = data.files.map((f) => [f.path, names(f.imports), importers((f as { imported_by?: unknown }).imported_by)])
  const head = `${sourceLine(data.source_id, data.source_name)}\n${heldLine(data.held, data.found)}`
  return head + table([x('file'), x('imports'), x('importedBy')], rows)
}

export function generateCallGraphMd(data: CallGraphExport): string {
  const section = (key: 'functions' | 'calls' | 'orphaned') =>
    `## ${x(key)}\n\n${heldLine(data.held[key], data.found[key])}`
  const functionRows = (rows: CallGraphExport['functions']) =>
    table(
      [x('function'), x('file'), x('line')],
      rows.map((f) => [f.full_name ?? f.name, f.file, f.line]),
    )
  let md = sourceLine(data.source_id, data.source_name)
  if (data.files_total !== undefined) {
    md += `- **${x('filesAnalyzed')}:** ${data.files_scanned ?? 0}/${data.files_total}\n`
  }
  md += `\n${section('functions')}${functionRows(data.functions)}${section('calls')}`
  md += table([x('caller'), x('callee'), x('line')], data.calls.map((c) => [c.from, c.to ?? c.to_name, c.line]))
  return md + section('orphaned') + functionRows(data.orphaned)
}

type PatternRow = Record<string, unknown> & {
  locations?: Array<{ file_path: string; start_line: number }>
  affected_locations?: Array<{ file_path: string; start_line: number }>
}

const places = (row: PatternRow): string =>
  (row.locations ?? row.affected_locations ?? []).map((l) => `${l.file_path}:${l.start_line}`).join(', ')

export function generatePatternsMd(data: PatternsExport): string {
  const p = (key: string) => t(`analytics.patterns.${key}`)
  const severity = t('analytics.findings.table.severity')
  const message = t('analytics.findings.table.message')
  const advice = t('analytics.findings.table.recommendation')
  const location = p('location')
  const list = (title: string, rows: object[], columns: string[], cells: (r: PatternRow) => unknown[]) =>
    rows.length ? `## ${title} (${rows.length})\n\n${table(columns, (rows as PatternRow[]).map(cells))}` : ''

  let md = `${sourceLine(data.source_id, data.source_name)}\n${x('snippetsLeftOut')}\n\n`
  md += heldLine(data.held, data.found)
  md += table([severity, x('count')], Object.entries(data.severity_distribution))
  md += list(p('duplicateCode'), data.duplicates, [severity, message, advice, location], (r) => [
    r.severity, r.description, r.suggestion, places(r),
  ])
  md += list(p('regexOpportunities'), data.regex, [severity, message, p('suggested'), location], (r) => [
    r.severity, r.description, r.suggested_regex, places(r),
  ])
  const metrics = [p('cc'), p('cognitive'), p('mi'), p('nesting')]
  md += list(p('complexityHotspots'), data.complexity, [location, severity, ...metrics], (r) => [
    places(r), r.severity, r.cyclomatic_complexity, r.cognitive_complexity, r.maintainability_index, r.nesting_depth,
  ])
  md += list(p('refactoringSuggestions'), data.refactoring, [severity, x('title'), message, location], (r) => [
    r.severity, r.title, r.description, places(r),
  ])
  return md
}
