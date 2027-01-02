// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** The cross-language scan is a task the panel follows (#22612): running, failed, lost, done. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { effectScope } from 'vue'
import { useCrossLanguageAnalysis } from '../useCrossLanguageAnalysis'
import type { UseCodeIntelAnalysisDeps } from '../codeIntelTypes'

const fetchWithAuth = vi.fn()
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: (...a: unknown[]) => fetchWithAuth(...a) }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getServiceUrl: async () => 'http://backend' } }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() }),
}))

const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body, text: async () => '' })
const urls = () => fetchWithAuth.mock.calls.map((c) => String(c[0]))
const statusReads = () => urls().filter((u) => u.includes('/cross-language/status/t1')).length
const starts = () => urls().filter((u) => u.includes('/cross-language/analyze')).length

let source = 's1'
let status = 'running'
let runningTaskId: string | null = null

function mount() {
  const scope = effectScope()
  const notify = vi.fn()
  const deps = {
    withSourceId: (u: string) => `${u}${u.includes('?') ? '&' : '?'}source_id=${source}`,
    t: (key: string) => key,
    notify,
  } as unknown as UseCodeIntelAnalysisDeps
  const api = scope.run(() => useCrossLanguageAnalysis(deps))!
  return { api, scope, notify }
}

describe('useCrossLanguageAnalysis scan task (#22612)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    source = 's1'
    status = 'running'
    runningTaskId = null
    fetchWithAuth.mockReset()
    fetchWithAuth.mockImplementation(async (url: string) => {
      if (url.includes('/analyze')) return ok({ status: 'running', task_id: url.includes('source_id=s2') ? 't2' : 't1' })
      if (url.includes('/status/')) return ok({ status })
      return ok({ status: 'empty', running_task_id: runningTaskId })
    })
  })
  afterEach(() => { vi.useRealTimers() })

  it('marks a detail list whose read failed as unread, not as empty', async () => {
    const { api } = mount()
    fetchWithAuth.mockImplementation(async (url: string) => {
      if (url.includes('/dto-mismatches')) return { ...ok({}), ok: false, status: 503 }
      if (url.includes('/summary')) return ok({ status: 'success', summary: { incomplete: ['gap'] } })
      return ok({ status: 'success', duplications: [], matches: [] })
    })
    await api.getCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(0)
    expect(api.crossLanguageAnalysis.value?.unread_sections).toEqual(['dto_mismatches'])
    expect(api.crossLanguageAnalysis.value?.incomplete).toEqual(['gap'])
  })

  it('stays running until the task completes, then reads the results', async () => {
    const { api } = mount()
    const run = api.runCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(4000)
    expect(api.loadingCrossLanguage.value).toBe(true)
    status = 'completed'
    await vi.advanceTimersByTimeAsync(2000)
    await run
    await vi.advanceTimersByTimeAsync(0)
    expect(api.loadingCrossLanguage.value).toBe(false)
    expect(api.crossLanguageError.value).toBe('')
    expect(urls().some((u) => u.includes('/cross-language/summary'))).toBe(true)
  })

  it.each([
    ['failed', 'analytics.codebase.crossLanguage.scanFailed'],
    ['unknown', 'analytics.codebase.crossLanguage.scanLost'],
  ])('shows a %s task and retry starts another', async (ending, message) => {
    const { api } = mount()
    status = ending
    const run = api.runCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(2000)
    await run
    expect(api.crossLanguageError.value).toBe(message)
    expect(api.loadingCrossLanguage.value).toBe(false)
    status = 'completed'
    const retry = api.retryCrossLanguage()
    await vi.advanceTimersByTimeAsync(2000)
    await retry
    expect(starts()).toBe(2)
    expect(api.crossLanguageError.value).toBe('')
  })

  it('tells a timed-out scan from another failure', async () => {
    const { api } = mount()
    fetchWithAuth.mockImplementation(async (url: string) =>
      url.includes('/analyze') ? ok({ task_id: 't1' }) : ok({ status: 'failed', reason: 'timeout' }),
    )
    const run = api.runCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(2000)
    await run
    expect(api.crossLanguageError.value).toBe('analytics.codebase.crossLanguage.scanFailed (systemStatus.state.timeout)')
  })

  it('answers a second request for a running scan with the same one', async () => {
    const { api } = mount()
    const first = api.runCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(2000)
    const second = api.runCrossLanguageAnalysis()
    expect(second).toBe(first)
    status = 'completed'
    await vi.advanceTimersByTimeAsync(2000)
    await second
    expect(starts()).toBe(1)
    expect(api.crossLanguageError.value).toBe('')
  })

  it('stays running for the new source when the old scan is dropped', async () => {
    const { api } = mount()
    void api.runCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(2000)
    source = 's2'
    void api.runCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(2000)
    expect(api.loadingCrossLanguage.value).toBe(true)
  })

  it.each([
    ['a scan of another source started', true],
    ['only the source changed', false],
  ])('says nothing of a start that fails after %s', async (_name, startsAnother) => {
    const { api, notify } = mount()
    let refuse: (reason: Error) => void = () => {}
    fetchWithAuth.mockImplementationOnce(() => new Promise((_resolve, reject) => { refuse = reject }))
    const old = api.runCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(0)
    source = 's2'
    if (startsAnother) void api.runCrossLanguageAnalysis()
    refuse(new Error('refused'))
    await old
    expect(api.crossLanguageError.value).toBe('')
    expect(api.loadingCrossLanguage.value).toBe(startsAnother)
    expect(notify).not.toHaveBeenCalled()
  })

  it('drops a failed scan once another source is read, and keeps it for its own', async () => {
    const { api } = mount()
    const run = api.runCrossLanguageAnalysis()
    status = 'failed'
    await vi.advanceTimersByTimeAsync(2000)
    await run
    await api.getCrossLanguageAnalysis()
    expect(api.crossLanguageError.value).not.toBe('')
    source = 's2'
    await api.getCrossLanguageAnalysis()
    expect(api.crossLanguageError.value).toBe('')
  })

  it('follows a run that was already going when the page opened', async () => {
    const { api } = mount()
    runningTaskId = 't1'
    await api.getCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(2000)
    expect(statusReads()).toBeGreaterThan(0)
    expect(starts()).toBe(0)
    expect(api.loadingCrossLanguage.value).toBe(true)
  })

  it.each([
    ['failed', 'analytics.codebase.crossLanguage.scanFailed'],
    ['unfinished', 'analytics.codebase.crossLanguage.scanUnfinished'],
    ['timed_out', 'analytics.codebase.crossLanguage.scanFailed (systemStatus.state.timeout)'],
  ])('says a %s last run above the earlier result, and retry runs it again', async (problem, message) => {
    const { api } = mount()
    fetchWithAuth.mockImplementation(async (url: string) => {
      if (url.includes('/analyze')) return ok({ task_id: 't1' })
      if (url.includes('/status/')) return ok({ status: 'running' })
      if (url.includes('/summary')) return ok({ status: 'success', summary: {}, last_run_problem: problem })
      return ok({ status: 'success' })
    })
    await api.getCrossLanguageAnalysis()
    expect(api.crossLanguageError.value).toBe(message)
    expect(api.crossLanguageAnalysis.value).not.toBeNull()
    void api.retryCrossLanguage()
    await vi.advanceTimersByTimeAsync(0)
    expect(starts()).toBe(1)
    expect(api.crossLanguageError.value).toBe('')
  })

  it.each([
    [403, 'common.permissionDenied.message'],
    [404, 'analytics.codebase.crossLanguage.scanLost'],
  ])('ends the following at once on a %s from the status route', async (code, message) => {
    const { api } = mount()
    fetchWithAuth.mockImplementation(async (url: string) =>
      url.includes('/analyze') ? ok({ task_id: 't1' }) : { ...ok({}), ok: false, status: code },
    )
    const run = api.runCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(0)
    await run
    expect(api.crossLanguageError.value).toBe(message)
    expect(api.loadingCrossLanguage.value).toBe(false)
    expect(statusReads()).toBe(1)
  })

  it('keeps following through an outage of a minute', async () => {
    const { api } = mount()
    const run = api.runCrossLanguageAnalysis()
    status = '' // unreadable
    await vi.advanceTimersByTimeAsync(60_000)
    expect(api.loadingCrossLanguage.value).toBe(true)
    status = 'completed'
    await vi.advanceTimersByTimeAsync(40_000)
    await run
    expect(api.crossLanguageError.value).toBe('')
  })

  it('says the state is unknown after a long outage, and follows the same task again', async () => {
    const { api } = mount()
    const run = api.runCrossLanguageAnalysis()
    status = ''
    await vi.advanceTimersByTimeAsync(6 * 60_000)
    await run
    expect(api.crossLanguageError.value).toBe('analytics.codebase.crossLanguage.scanLost')
    status = 'running'
    runningTaskId = 't1'
    const before = statusReads()
    await api.getCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(2000)
    expect(statusReads()).toBeGreaterThan(before)
    expect(api.loadingCrossLanguage.value).toBe(true)
    expect(api.crossLanguageError.value).toBe('')
    expect(starts()).toBe(1)
  })

  it("picks up the new source's running task before the old scan is dropped", async () => {
    const { api } = mount()
    void api.runCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(2000)
    source = 's2'
    runningTaskId = 't2'
    await api.getCrossLanguageAnalysis() // no timer tick: the old scan still counts as scanning
    await vi.advanceTimersByTimeAsync(0)
    expect(urls().some((u) => u.includes('/cross-language/status/t2'))).toBe(true)
  })

  it.each([
    ['the page is left', (scope: ReturnType<typeof effectScope>) => scope.stop()],
    ['the source changes', () => { source = 's2' }],
  ])('stops polling when %s', async (_name, leave) => {
    const { api, scope, notify } = mount()
    const run = api.runCrossLanguageAnalysis()
    await vi.advanceTimersByTimeAsync(2000)
    leave(scope)
    await vi.advanceTimersByTimeAsync(2000)
    const seen = statusReads()
    await vi.advanceTimersByTimeAsync(10000)
    await run
    expect(statusReads()).toBe(seen)
    expect(notify).not.toHaveBeenCalled()
  })
})
