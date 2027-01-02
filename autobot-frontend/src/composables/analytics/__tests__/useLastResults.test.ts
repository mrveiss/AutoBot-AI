// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Issue #20491: the last finished results are shown, and never in place of newer ones. */
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, effectScope, nextTick, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import apiClient from '@/utils/ApiClient'
import { useLastResults, type LastResultEntry } from '../useLastResults'
import { cachedResultTime, followGoingRun } from '../resultTimes'
import {
  lastResultEntries,
  READ_ELSEWHERE,
  useCodebaseLastResults,
  type CodebaseLastResultsDeps,
} from '../useCodebaseLastResults'

vi.mock('@/utils/ApiClient', () => ({ default: { call: vi.fn() } }))

const call = vi.mocked(apiClient.call) as unknown as ReturnType<typeof vi.fn>
const COMPLETED = '2027-01-02T13:05:00Z'
/** Finished before anything the test puts on screen. */
const EARLIER = '2000-01-01T00:00:00Z'
const answer = (extra: Record<string, unknown> = {}) => ({
  status: 'success',
  section: 'ownership',
  completed_at: COMPLETED,
  stale: false,
  result: { value: 'stored' },
  ...extra,
})

function setup(initial: unknown = null) {
  const data = ref<unknown>(initial)
  const busy = ref(false)
  const source = ref('one')
  const entry: LastResultEntry = {
    section: 'ownership',
    current: () => data.value,
    busy: () => busy.value,
    apply: (result) => {
      data.value = result
    },
  }
  const results = effectScope().run(() => useLastResults([entry], () => source.value))!
  return { data, busy, source, results }
}

/** An answer that arrives when the test says so. */
function held() {
  let release: (value: unknown) => void = () => undefined
  call.mockReturnValueOnce(new Promise((done) => (release = done)))
  return (value: unknown) => release(value)
}

describe('useLastResults (#20491)', () => {
  beforeEach(() => {
    call.mockReset()
    call.mockResolvedValue(answer())
  })

  it('applies the stored result when the page is opened', async () => {
    const { data, results } = setup()
    await flushPromises()

    expect(call).toHaveBeenCalledWith('get', '/api/analytics/codebase/last-results/{section}', {
      path: { section: 'ownership' },
      query: { source_id: 'one' },
    })
    expect(data.value).toEqual({ value: 'stored' })
    expect(results.time('ownership')).toMatchObject({ completedAt: COMPLETED, stale: false })
  })

  it.each([
    ['a filtered run that is not stored', EARLIER],
    ['a scanned file', EARLIER],
    ['a run whose result was not kept', undefined],
  ])('leaves a newer result of this page when read again: %s', async (_case, completedAt) => {
    const { data, results } = setup()
    await flushPromises()
    data.value = ['from this page']
    call.mockResolvedValue(answer({ completed_at: completedAt }))
    await results.load()

    expect(data.value).toEqual(['from this page'])
    expect(results.time('ownership')?.completedAt).toBeUndefined()
  })

  it('keeps it on "Refresh All" and replaces it when asked by name', async () => {
    const { data, results } = setup()
    await flushPromises()
    data.value = { value: 'from this page' }
    call.mockResolvedValue(answer({ completed_at: '2999-01-01T00:00:00Z' }))
    await results.load()
    expect(data.value).toEqual({ value: 'from this page' })

    await results.load(['ownership'], true)
    expect(data.value).toEqual({ value: 'stored' })
  })

  it('keeps the time of a shown result when a later read finds none', async () => {
    const { results } = setup()
    await flushPromises()
    call.mockResolvedValue(answer({ status: 'no_data', result: undefined, completed_at: undefined }))
    await results.load()

    expect(results.time('ownership')?.completedAt).toBe(COMPLETED)
  })

  it('keeps the time of a shown result when a later read finds one too large', async () => {
    const { results } = setup()
    await flushPromises()
    call.mockResolvedValue(answer({ status: 'too_large', result: undefined }))
    await results.load()

    expect(results.time('ownership')).toMatchObject({ completedAt: COMPLETED, tooLarge: true, overShown: true })
  })

  it('drops the time once the section holds another result', async () => {
    const { data, results } = setup()
    await flushPromises()
    data.value = { value: 'newer' }

    expect(results.time('ownership')).toBeUndefined()
  })

  it('leaves a result that arrived after the read started', async () => {
    const release = held()
    const { data, results } = setup()
    data.value = { value: 'newer' }
    release(answer())
    await flushPromises()

    expect(data.value).toEqual({ value: 'newer' })
    expect(results.time('ownership')).toBeUndefined()
  })

  it('applies nothing while a run is going', async () => {
    const release = held()
    const { data, busy } = setup()
    busy.value = true
    release(answer())
    await flushPromises()

    expect(data.value).toBeNull()
  })

  it('applies nothing for another source than the chosen one', async () => {
    const release = held()
    const { data, source } = setup()
    source.value = '' // no newer read starts, so only the source check stands in the way
    await nextTick()
    release(answer())
    await flushPromises()

    expect(data.value).toBeNull()
  })

  it('leaves the section as it is for no_data', async () => {
    call.mockResolvedValue(answer({ status: 'no_data', result: undefined }))
    const { data, results } = setup()
    await flushPromises()

    expect(data.value).toBeNull()
    expect(results.time('ownership')).toBeUndefined()
  })

  it('says that a result was too large to keep', async () => {
    call.mockResolvedValue(answer({ status: 'too_large', result: undefined }))
    const { results } = setup()
    await flushPromises()

    expect(results.time('ownership')).toMatchObject({ tooLarge: true })
  })

  it('keeps what the section holds when the read fails', async () => {
    call.mockRejectedValue(new Error('503'))
    const { data, results } = setup({ value: 'shown' })
    await flushPromises()

    expect(data.value).toEqual({ value: 'shown' })
    expect(results.time('ownership')).toMatchObject({ error: '503' })
  })
})

describe('the list of stored sections (#20491)', () => {
  it('has an entry or a named place for every AnalysisSection', () => {
    const types = resolve(dirname(fileURLToPath(import.meta.url)), '../../../types/generated/api.ts')
    const line = readFileSync(types, 'utf-8').match(/AnalysisSection: ([^;]+);/)![1]
    const sections = [...line.matchAll(/"(\w+)"/g)].map((m) => m[1])
    // Building the list reads none of the page's refs.
    const deps = { intel: {}, callGraph: {}, sourceId: () => '' } as unknown as CodebaseLastResultsDeps
    const listed = lastResultEntries(deps).map((e) => e.section)

    expect([...listed, ...Object.keys(READ_ELSEWHERE)].sort()).toEqual(sections.sort())
  })
})

describe('how the custom entries apply a stored result (#20491)', () => {
  const page = () => {
    const intel = {
      environmentAnalysis: ref<unknown>(null),
      loadingEnvAnalysis: ref(false),
      llmFilteringResult: ref<unknown>(null),
      securityFindings: ref<unknown>(null),
      loadingSecurityFindings: ref(false),
      takeStoredFindings: vi.fn(),
    }
    const callGraph = { data: ref<unknown>({ nodes: [] }), summary: ref<unknown>(null), orphaned: ref<unknown>([]), loading: ref(false) }
    const deps = { intel, callGraph, sourceId: () => 'src' } as unknown as CodebaseLastResultsDeps
    const entries = lastResultEntries(deps)
    return { intel, callGraph, of: (section: string) => entries.find((e) => e.section === section)! }
  }

  it('puts the call graph, its summary and its unconnected functions in place', () => {
    const { callGraph, of } = page()
    of('call_graph').apply({ status: 'success', call_graph: { nodes: [{ id: 'a' }], edges: [] }, summary: { total: 1 }, orphaned_functions: ['a'] })

    expect(callGraph.data.value).toEqual({ nodes: [{ id: 'a' }], edges: [] })
    expect(callGraph.summary.value).toEqual({ total: 1 })
    expect(callGraph.orphaned.value).toEqual(['a'])
  })

  it('counts unconnected functions of a graph without a node as content', async () => {
    const callGraph = { data: ref<unknown>(null), summary: ref<unknown>(null), orphaned: ref<unknown>([]), loading: ref(false) }
    const deps = { intel: page().intel, callGraph, sourceId: () => 'src' } as unknown as CodebaseLastResultsDeps
    const entry = lastResultEntries(deps).find((e) => e.section === 'call_graph')!
    call.mockReset()
    call.mockResolvedValue(answer({ status: 'no_data', result: undefined }))
    const results = effectScope().run(() => useLastResults([entry], () => 'src'))!
    await flushPromises()
    callGraph.data.value = { nodes: [], edges: [] }
    callGraph.orphaned.value = ['lonely']
    call.mockResolvedValue(answer({ result: { call_graph: { nodes: [{ id: 'a' }], edges: [] } } }))
    await results.load()

    expect(callGraph.orphaned.value).toEqual(['lonely'])
    expect(callGraph.data.value).toEqual({ nodes: [], edges: [] })
  })

  it('reads the findings by name, so each is handed over as asked for', async () => {
    const takeStoredFindings = vi.fn()
    const refs = new Map<string | symbol, unknown>()
    const intel = new Proxy(
      { takeStoredFindings },
      {
        get: (target, key) => {
          if (key === 'takeStoredFindings') return target.takeStoredFindings
          if (!refs.has(key)) refs.set(key, ref<unknown>(null))
          return refs.get(key)
        },
      },
    )
    const stored = { status: 'success', findings: [] }
    call.mockReset()
    call.mockResolvedValue(answer({ status: 'no_data', result: undefined }))
    let reread: () => Promise<void> = async () => undefined
    mount(
      defineComponent({
        setup() {
          const callGraph = { data: ref(null), summary: ref(null), orphaned: ref([]), loading: ref(false) }
          const deps = { intel, callGraph, sourceId: () => 'src' } as unknown as CodebaseLastResultsDeps
          reread = useCodebaseLastResults(deps).rereadFindings
          return () => null
        },
      }),
    )
    await flushPromises()
    call.mockResolvedValue(answer({ result: stored }))
    await reread()

    expect(takeStoredFindings.mock.calls).toEqual([
      ['security', stored, true],
      ['performance', stored, true],
      ['redis', stored, true],
    ])
  })

  it('hands stored findings over, with whether they were asked for by name', () => {
    const { intel, of } = page()
    const stored = { status: 'success', findings: [{ title: 't' }], total_findings: 1 }
    of('security_findings').apply(stored, true)

    expect(intel.takeStoredFindings).toHaveBeenCalledWith('security', stored, true)
  })

  it('maps the environment result and its filtering note', () => {
    const { intel, of } = page()
    const filtering = { enabled: true, model: 'm', original_count: 2, filtered_count: 1, reduction_percent: 50, filter_priority: null }
    of('environment').apply({ status: 'success', total_hardcoded_values: 1, llm_filtering: filtering })

    expect(intel.environmentAnalysis.value).toMatchObject({ total_hardcoded_values: 1 })
    expect(intel.llmFilteringResult.value).toEqual(filtering)
  })
})

describe('what a cached route says when it has no result to show (#20491)', () => {
  it('names why, without a time', () => {
    expect(cachedResultTime({ status: 'no_data', reason: 'too_large' })).toEqual({ tooLarge: true, latestRun: undefined })
    expect(cachedResultTime({ status: 'no_data', reason: 'unreadable' })?.error).toBe('unreadable')
  })

  it('follows a going run and reads again when it ends', async () => {
    const follow = vi.fn(async () => true)
    const reread = vi.fn()
    await followGoingRun({ latest_run: 'running', latest_task_id: 't1' }, follow, reread)

    expect(follow).toHaveBeenCalledWith('t1')
    expect(reread).toHaveBeenCalledOnce()
  })

  it('follows nothing when no run is going, and reads nothing when the run is followed already', async () => {
    const follow = vi.fn(async () => false)
    const reread = vi.fn()
    await followGoingRun({ latest_run: 'failed', latest_task_id: 't1' }, follow, reread)
    await followGoingRun({ latest_run: 'running', latest_task_id: 't1' }, follow, reread)

    expect(follow).toHaveBeenCalledOnce()
    expect(reread).not.toHaveBeenCalled()
  })
})
