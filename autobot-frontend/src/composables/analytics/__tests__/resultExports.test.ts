// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Issue #24509: the code intelligence findings, dependency, change impact and score exports hold
 * every row the page holds, name the source and time of the run, and group findings by kind and
 * severity.
 */
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, ref, type Ref } from 'vue'

const saved = vi.hoisted(() => vi.fn())

// Partial: the module graph (debugUtils -> log/createLogger) needs the rest of the kit.
vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  saveTextFile: (...args: unknown[]) => saved(...args),
  isoTimestampStamp: () => 'TS',
}))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/config/AppConfig.js', () => ({
  default: { getServiceUrl: vi.fn(() => Promise.resolve('http://backend.test')) },
}))

import { loadLocaleMessages } from '@/i18n'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { useCodebaseExport, type SectionType } from '../useCodebaseExport'
import { useCodeIntelScores } from '../useCodeIntelScores'
import { buildFindingsExport, buildScoresExport, readDependencyRun } from '../resultExports'
import { buildCallGraphExport, buildPatternExport } from '../sectionExportData'
import { useSectionExports } from '../useSectionExports'
import type { UseCodeIntelAnalysisDeps } from '../codeIntelTypes'

const RAN_AT = '2027-01-01T10:00:00+00:00'

async function exported(section: SectionType, data: unknown, format: 'md' | 'json'): Promise<string> {
  saved.mockClear()
  const { exportSection } = useCodebaseExport({
    sectionData: { [section]: ref(data) } as unknown as Record<SectionType, Ref<unknown>>,
    exportingReport: ref(false),
    progressStatus: ref(''),
    reportStatus: vi.fn(),
    withSourceId: (u) => u,
    notify: vi.fn(),
    t: (k) => k,
    sourceName: (id) => (id === 'atlas' ? 'Atlas project' : undefined),
  })
  await exportSection(section, format)
  expect(saved).toHaveBeenCalledTimes(1)
  return saved.mock.calls[0][0] as string
}

const security = (i: number) => ({
  severity: i % 2 ? 'high' : 'critical',
  vulnerability_type: 'sql_injection',
  file_path: `src/sec-${i}.py`,
  line_start: i + 1,
  description: `security message ${i}`,
})

beforeAll(() => loadLocaleMessages('en'))
beforeEach(() => {
  vi.mocked(fetchWithAuth).mockReset()
})

describe('code intelligence findings export (#24509)', () => {
  const rows = Array.from({ length: 5000 }, (_, i) => security(i))
  const data = () =>
    buildFindingsExport(
      { security: { source_id: 'atlas', ran_at: RAN_AT, found: 6000 } },
      { security: rows as never, performance: null, redis: null },
    )

  it('holds every finding the page holds, far more than it draws, and both numbers', async () => {
    const json = JSON.parse(await exported('code-findings', data(), 'json'))
    expect(json.lists[0].findings).toHaveLength(5000)
    expect(json.lists[0]).toMatchObject({ found: 6000, held: 5000, source_id: 'atlas', ran_at: RAN_AT })

    const md = await exported('code-findings', data(), 'md')
    expect(md).toContain('This file holds 5000 of 6000.')
    expect(md.match(/security message \d+/g)).toHaveLength(5000)
    expect(md).toContain('Atlas project (atlas)')
    expect(md).toContain(RAN_AT)
  })

  it('groups by kind and severity with counts, then one line per finding', async () => {
    const md = await exported('code-findings', data(), 'md')
    expect(md).toContain('| sql_injection | critical | 2500 |')
    expect(md).toContain('| sql_injection | high | 2500 |')
    expect(md).toContain('### sql_injection - critical (2500)')
    expect(md).toContain('| src/sec-0.py | 1 | security message 0 |')
    expect(md.indexOf('- critical (2500)')).toBeLessThan(md.indexOf('- high (2500)'))
  })

  it('keeps a pipe, a backtick and a newline inside their cell, and names the function', async () => {
    const finding = { ...security(1), description: 'a | b `c`\nd', metrics: { function_name: 'load_all' } }
    const one = buildFindingsExport({ performance: {} }, { security: null, performance: [finding] as never, redis: null })
    const md = await exported('code-findings', one, 'md')
    expect(md).toContain('| src/sec-1.py | 2 | load_all | a \\| b \\`c\\` d |')
  })

  it('leaves the quoted code out of the file and says so', async () => {
    const quoting = { ...security(1), current_code: 'QUOTED_FROM_THE_FILE', optimized_code: 'QUOTED_FROM_THE_FILE' }
    const one = buildFindingsExport({ security: {} }, { security: [quoting] as never, performance: null, redis: null })
    const json = await exported('code-findings', one, 'json')
    const md = await exported('code-findings', one, 'md')
    expect(json + md).not.toContain('QUOTED_FROM_THE_FILE')
    expect(JSON.parse(json).omitted_fields).toContain('current_code')
    expect(md).toContain('Code snippets are left out of this file.')
  })

  it('exports a run with no finding, and names a failed list with the time of the rows it kept', async () => {
    const data = buildFindingsExport(
      { security: { ran_at: RAN_AT, found: 0 }, performance: { failed: true }, redis: { failed: true, ran_at: RAN_AT } },
      { security: [], performance: null, redis: [security(3)] as never },
    )
    const md = await exported('code-findings', data, 'md')
    expect(md).toContain('This file holds 0 of 0.')
    expect(md.match(/The last run of this list failed\./g)).toHaveLength(2)
    expect(md).toContain(`The rows below are from the earlier run of ${RAN_AT}.`)
    expect(md).toContain('security message 3')
  })

  it('carries recommendation and OWASP category, and escapes markup characters', async () => {
    const finding = { ...security(1), description: '<img> [x](y)', recommendation: 'bind it', owasp_category: 'A03' }
    const one = buildFindingsExport({ security: {} }, { security: [finding] as never, performance: null, redis: null })
    const md = await exported('code-findings', one, 'md')
    expect(md).toContain('| \\<img> \\[x\\](y) | bind it | A03 |')
  })

  it('records a failed run', async () => {
    vi.mocked(fetchWithAuth).mockImplementation(() => Promise.resolve(new Response('{}', { status: 500 })))
    const scores = useCodeIntelScores({
      sourceIdQuery: computed(() => ({ source_id: 'atlas' })),
      withSourceId: (u: string) => `${u}?source_id=atlas`,
    } as unknown as UseCodeIntelAnalysisDeps)
    await scores.loadSecurityFindings()
    expect(scores.codeFindingsExport.value?.lists).toEqual([
      expect.objectContaining({ list: 'security', failed: true, held: 0 }),
    ])
  })

  it('is nothing before any list has run', () => {
    expect(buildFindingsExport({}, { security: null, performance: null, redis: null })).toBeNull()
  })

  it('takes source, time and the found number from each run', async () => {
    vi.mocked(fetchWithAuth).mockImplementation(() =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            status: 'success', source_id: 'atlas', timestamp: RAN_AT, total_findings: 9,
            summary: { files_analyzed: 3 }, findings: [security(0)],
          }),
          { status: 200 },
        ),
      ),
    )
    const scores = useCodeIntelScores({
      sourceIdQuery: computed(() => ({ source_id: 'atlas' })),
      withSourceId: (u: string) => `${u}?source_id=atlas`,
    } as unknown as UseCodeIntelAnalysisDeps)
    await scores.loadSecurityFindings()
    expect(scores.codeFindingsExport.value?.lists).toEqual([
      expect.objectContaining({
        list: 'security', source_id: 'atlas', ran_at: RAN_AT, found: 9, held: 1, files_analyzed: 3,
      }),
    ])
  })
})

describe('dependency, impact and score exports (#24509)', () => {
  it('dependencies: every loop the page holds, with the number the run found', async () => {
    const data = readDependencyRun(
      {
        status: 'success',
        completed_at: RAN_AT,
        dependency_data: {
          nodes: [], edges: [],
          circular_dependencies: [
            { modules: ['loop/a.py', 'loop/b.py'], severity: 'high' },
            ['loop/c.py', 'loop/d.py'],
          ],
          external_dependencies: [{ package: 'requests', usage_count: 4 }],
          modules: [{ path: 'mod/a.py', imports: ['os', 'sys'] }],
          import_relationships: [{ source: 'mod/a.py', target: 'requests' }],
          summary: { circular_dependency_count: 70, external_dependency_count: 1, total_modules: 1 },
        },
      },
      'atlas',
    )
    const md = await exported('dependencies', data, 'md')
    expect(md).toContain('This file holds 2 of 70.')
    expect(md).toContain('| high | loop/a.py ↔ loop/b.py |')
    expect(md).toContain('loop/c.py ↔ loop/d.py')
    expect(md).toContain('| requests | 4 |')
    expect(md).toContain('| mod/a.py | 2 |')
    expect(md).toContain('| mod/a.py | requests |')
    expect(md).toContain('Atlas project (atlas)')
    expect(md).toContain(RAN_AT)
    const json = JSON.parse(await exported('dependencies', data, 'json'))
    expect(json.circular_dependencies).toHaveLength(2)
    expect(json.run).toEqual({ source_id: 'atlas', ran_at: RAN_AT })
  })

  it('change impact: node, callers, unresolved edges and that the answer is partial', async () => {
    const run = {
      node_id: 'pkg.mod.fn', source_id: 'atlas', ran_at: RAN_AT,
      result: {
        indexed: true, reached: Array.from({ length: 300 }, (_, i) => `pkg.caller_${i}`),
        resolved_edge_count: 300, unresolved_edge_count: 2, skipped_edges: [{ raw: 'helper' }],
        max_depth: 5, depth_reached: 2,
      },
    }
    const md = await exported('change-impact', run, 'md')
    expect(md).toContain('pkg.mod.fn')
    expect(md.match(/pkg\.caller_\d+/g)).toHaveLength(300)
    expect(md).toContain('lower bound')
    expect(md).toContain('This file holds 1 of 2.')
    expect(md).toContain('helper')
    expect(md).toContain(RAN_AT)
  })

  it('scores: every score, suggestion, stored analysis and finding of the section', async () => {
    const data = buildScoresExport(
      {
        source_id: 'atlas',
        security: {
          security_score: 61, grade: 'C', risk_level: 'high', status_message: '', total_findings: 8,
          critical_issues: 1, high_issues: 2, files_analyzed: 40, severity_breakdown: { critical: 1 },
          owasp_breakdown: {}, ran_at: RAN_AT,
        },
        performance: null, redis: null, health: null, quality: null, code_health: null,
        suggestions: [
          { id: 's1', type: 'refactoring', priority: 'high', title: 'split it', description: 'too long', impact: 'shorter' },
        ],
        findings: buildFindingsExport(
          { security: {} },
          { security: [security(0)] as never, performance: null, redis: null },
        )!.lists,
      },
      {
        analyses: Array.from({ length: 50 }, (_, i) => ({ id: `${i}`, filename: `stored-${i}.py` })),
        trends: [],
      },
    )
    const md = await exported('code-intelligence', data, 'md')
    expect(md).toContain(`| Security | 61 | C | 8 | 40 | ${RAN_AT} |`)
    expect(md).toContain('| split it | too long | shorter |')
    expect(md).toContain('## Not in this file')
    expect(md).toContain('- Quality Score')
    expect(md).toContain('- Performance Issues')
    expect(md.match(/stored-\d+\.py/g)).toHaveLength(50)
    expect(md).toContain('Only the newest 50 stored analyses are listed.')
    expect(md).toContain('security message 0')
    expect(md).toContain('Atlas project (atlas)')
  })
})

describe('exports of the views that hold part of a run (#24514)', () => {
  it('pattern rows lose quoted code, and the file says it holds fewer than were found', async () => {
    const data = buildPatternExport({
      report: { analysis_summary: { total_patterns_found: 40 }, severity_distribution: { high: 1 } },
      duplicates: [{ description: 'd', canonical_code: 'secret = 1' }],
      regex: [], complexity: [], refactoring: [],
    })
    expect(JSON.stringify(data?.duplicates)).not.toContain('secret')
    expect(data?.severity_distribution).toEqual({ high: 1 })
    expect(await exported('pattern-analysis', data, 'md')).toContain('patterns: This file holds 1 of 40.')
  })

  it('the call graph is exported when it has only functions nothing calls', () => {
    const data = buildCallGraphExport(null, { orphaned_functions: 12 }, [{ full_name: 'a' }] as never)
    expect(data?.shortfalls).toEqual([{ list: 'orphaned_functions', held: 1, found: 12 }])
  })

  it('a file built from rows names the source they arrived for, not one selected later', async () => {
    const selectedSource = ref({ id: 'atlas', name: 'Atlas project' })
    const systemOverview = ref<object | null>(null)
    const deps = {
      selectedSource, systemOverview, declarationPages: {}, callGraphOrphaned: ref([]),
      communicationPatterns: ref(null), codeQuality: ref(null), performanceMetrics: ref(null),
      importTreeData: ref(null), callGraphData: ref(null), callGraphSummary: ref(null),
      exportingReport: ref(false), progressStatus: ref(''), reportStatus: vi.fn(),
      withSourceId: (u: string) => u, notify: vi.fn(), t: (key: string) => key,
    }
    const { handleExportSection } = useSectionExports(deps as unknown as Parameters<typeof useSectionExports>[0])
    systemOverview.value = { active_connections: 2 }
    selectedSource.value = { id: 'other', name: 'Other' }

    saved.mockClear()
    await handleExportSection('system-overview', 'json')

    expect(JSON.parse(saved.mock.calls.at(-1)![0] as string)).toEqual({ active_connections: 2, source_id: 'atlas' })
  })
})
