// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Author: mrveiss
/** The folder analyses of the Dev Tools page (#20973): one route each, and how a run can end. */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { HttpError, RequestTimeoutError } from '@autobot/ui'

const call = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { call } }))

import { ANALYSIS_TIMEOUT_MS, useDevSpeedupAnalysis, type AnalysisKind, type AnalysisReport } from '@/composables/useDevSpeedupAnalysis'

const files = { seen: 2, read: 2, not_read: 0, removed: 0, failed_to_index: 0, left_out_large: 0 }
const block = { content_preview: 'x = 1', locations: [['a.py', 1], ['b.py', 9]], total_places: 25, capped: true, size_lines: 5 }

/** One answer per route, and the report it becomes. */
const ROUTES: [AnalysisKind, unknown, Partial<AnalysisReport>][] = [
  [
    'patterns',
    { patterns: [{ pattern_type: 'Star Imports', occurrences: [['a.py', 3]], total_occurrences: 50, suggestion: 's', capped: true }], capped: true },
    { total: 50, capped: true, rows: [{ locations: ['a.py:3'], title: 'Star Imports', note: 's' }] },
  ],
  [
    'dead-code',
    { potential_dead_code: [{ type: 'Dead if conditions', file: 'a.py', line: 2, content: 'if False:', suggestion: 's' }], total_issues: 1 },
    { total: 1, rows: [{ locations: ['a.py:2'], title: 'Dead if conditions', note: 's', excerpt: 'if False:' }] },
  ],
  [
    'quality',
    { quality_issues: [{ issue_type: 'Naming Convention', file_path: 'a.py', line_number: 4, description: 'd', suggestion: 's' }], total_issues: 1 },
    { total: 1, rows: [{ locations: ['a.py:4'], title: 'Naming Convention', note: 'd. s' }] },
  ],
  [
    'imports',
    { most_used_modules: [['os', 7]], potential_unused_imports: [{ file: 'a.py', line: 1, import: 'import os' }], total_potential_unused_imports: 30, capped: true },
    { total: 30, capped: true, counts: [{ name: 'os', count: 7, capped: true }] },
  ],
  [
    'duplicates',
    { total_duplicates: 1, function_duplicates: [], code_block_duplicates: [block], capped: true },
    { total: 1, capped: false, rows: [{ locations: ['a.py:1', 'b.py:9'], title: '', excerpt: 'x = 1', blockLines: 5, places: 25 }] },
  ],
]

describe('useDevSpeedupAnalysis', () => {
  beforeEach(() => {
    call.mockReset()
  })

  it.each(ROUTES)('requests /%s once for the folder and reports its answer', async (kind, results, report) => {
    call.mockResolvedValue({ results: { files, ...(results as object) } })
    const { state, run } = useDevSpeedupAnalysis()

    await run(kind, 'my folder')

    expect(call).toHaveBeenCalledTimes(1)
    expect(call.mock.calls[0].slice(0, 2)).toEqual(['get', `/api/dev-speedup/${kind}`])
    expect(call.mock.calls[0][2]).toMatchObject({ query: { path: 'my folder' }, maxRetries: 1, timeout: ANALYSIS_TIMEOUT_MS })
    expect(state.value).toMatchObject({ status: 'done', report })
  })

  it.each([
    [HttpError.withDetail(400, 'Bad Request', 'Invalid path'), { status: 'refused', message: 'Invalid path' }],
    [HttpError.withDetail(500, 'Server Error', 'Pattern analysis failed'), { status: 'failed', message: 'Pattern analysis failed' }],
    [new HttpError(504, 'Gateway Timeout'), { status: 'timeout' }],
    [new RequestTimeoutError(1000), { status: 'timeout' }],
  ])('tells a refusal, a failure and a time limit apart (%#)', async (error, expected) => {
    call.mockRejectedValue(error)
    const { state, run } = useDevSpeedupAnalysis()

    await run('patterns', 'src')

    expect(state.value).toEqual(expected)
  })

  it.each([
    ['not_read', true],
    ['failed_to_index', true],
    ['left_out_large', true],
    ['removed', false],
  ])('knows whether %s leaves the counts incomplete', async (field, incomplete) => {
    call.mockResolvedValue({ results: { potential_dead_code: [], total_issues: 0, files: { ...files, [field]: 1 } } })
    const { state, run } = useDevSpeedupAnalysis()

    await run('dead-code', 'src')

    expect(state.value).toMatchObject({ report: { incomplete } })
  })

  it('does not let a late answer of an older run replace the newer one', async () => {
    let answerOlder: (value: unknown) => void = () => {}
    call.mockImplementationOnce(() => new Promise((resolve) => (answerOlder = resolve)))
    call.mockResolvedValueOnce({ results: { potential_dead_code: [], total_issues: 0, files } })
    const { state, run } = useDevSpeedupAnalysis()

    const older = run('patterns', 'src')
    await run('dead-code', 'src')
    answerOlder({ results: { patterns: [{ pattern_type: 'p', occurrences: [['a.py', 1]], total_occurrences: 1, suggestion: 's' }] } })
    await older

    expect(call.mock.calls[0][2].signal.aborted).toBe(true)
    expect(state.value).toMatchObject({ status: 'done', report: { total: 0 } })
  })

  it('stops waiting on cancel and ignores what comes after', async () => {
    let fail: (reason: unknown) => void = () => {}
    call.mockImplementation(() => new Promise((_resolve, reject) => (fail = reject)))
    const { state, run, cancel } = useDevSpeedupAnalysis()

    const running = run('quality', 'src')
    expect(state.value.status).toBe('running')
    cancel()
    fail(new DOMException('aborted', 'AbortError'))
    await running

    expect(call.mock.calls[0][2].signal.aborted).toBe(true)
    expect(state.value.status).toBe('cancelled')
  })
})
