// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Issue #20491: a pattern analysis that outlives the page's wait ends with an error that says so. */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, effectScope } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'

vi.mock('@/utils/ApiClient', () => ({ default: { get: vi.fn(), call: vi.fn() } }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getServiceUrl: vi.fn(async () => 'http://backend.test') } }))

import { loadLocaleMessages } from '@/i18n'
import apiClient from '@/utils/ApiClient'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { TASK_PICKUP_MAX_MS, TASK_WAIT_MAX_MS } from '@/composables/taskWait'
import { usePatternAnalysis } from '@/composables/usePatternAnalysis'

const answer = (body: unknown) => new Response(JSON.stringify(body))

// A sentence comes from the app's own instance, which starts with no texts.
beforeAll(() => loadLocaleMessages('en'))

describe('usePatternAnalysis at the end of the wait (#20491)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.mocked(fetchWithAuth).mockImplementation(async (url) =>
      answer(String(url).includes('/status/') ? { status: 'running', task_id: 't1' } : { task_id: 't1' }),
    )
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('settles, stops analyzing and says that the page stopped waiting', async () => {
    const analysis = effectScope().run(() => usePatternAnalysis((url) => `${url}?source_id=a`))!
    const outcome = analysis.analyzePatterns(undefined)
    await vi.advanceTimersByTimeAsync(TASK_WAIT_MAX_MS)

    expect(await outcome).toBe(false)
    expect(analysis.analyzing.value).toBe(false)
    expect(analysis.error.value).toContain('stopped waiting after 60 minutes')
  })
})

describe('usePatternAnalysis when the page is opened again (#20491)', () => {
  const report = { analysis_summary: { total_patterns_found: 2 }, duplicate_patterns: [{ description: 'd' }] }
  const open = async (kept: Record<string, unknown>) => {
    vi.mocked(apiClient.call).mockResolvedValue(kept as never)
    const analysis = effectScope().run(() => usePatternAnalysis((url) => `${url}?source_id=a`))!
    await analysis.getCachedSummary()
    await (vi.isFakeTimers() ? vi.advanceTimersByTimeAsync(10) : flushPromises())
    return analysis
  }

  it('shows the kept full run with when it was made', async () => {
    const analysis = await open({ status: 'success', result: report, completed_at: '2027-01-02T13:05:00Z' })

    expect(analysis.duplicatePatterns.value).toEqual(report.duplicate_patterns)
    expect(analysis.reportTime.value?.completedAt).toBe('2027-01-02T13:05:00Z')
  })

  it('follows a run that is still going to its result', async () => {
    vi.mocked(fetchWithAuth).mockImplementation(async () => answer({ status: 'completed', result: report }))
    const analysis = await open({ status: 'success', result: report, latest_run: 'running', latest_task_id: 't2' })

    expect(vi.mocked(fetchWithAuth).mock.calls.some(([url]) => String(url).includes('/status/t2'))).toBe(true)
    expect(analysis.analyzing.value).toBe(false)
  })
  it('follows the run of the new source, and shows nothing of the one that was left', async () => {
    vi.useFakeTimers()
    let status = 'running'
    vi.mocked(fetchWithAuth).mockImplementation(async () => answer({ status, result: report }))
    const page = async (id: string) => {
      vi.mocked(apiClient.call).mockResolvedValue({ status: 'no_data', latest_run: 'running', latest_task_id: id } as never)
      vi.mocked(apiClient.get).mockResolvedValue({ has_cached_data: false } as never)
      let analysis!: ReturnType<typeof usePatternAnalysis>
      const wrapper = mount(
        defineComponent({ setup: () => { analysis = usePatternAnalysis((url) => `${url}?source_id=${id}`); return () => null } }),
      )
      await analysis.getCachedSummary()
      await vi.advanceTimersByTimeAsync(5000)
      return { analysis, wrapper }
    }
    const a = await page('a1')
    a.wrapper.unmount()
    const b = await page('b1')
    status = 'completed'
    await vi.advanceTimersByTimeAsync(10000)

    expect(a.analysis.analysisReport.value).toBeNull()
    expect(b.analysis.duplicatePatterns.value).toEqual(report.duplicate_patterns)
    vi.useRealTimers()
  })
  it.each([
    ['too large', () => vi.mocked(apiClient.call).mockResolvedValue({ status: 'too_large' } as never)],
    ['could not be read', () => vi.mocked(apiClient.call).mockRejectedValue(new Error('503'))],
  ])('says that the kept run is %s', async (text, serve) => {
    serve()
    vi.mocked(apiClient.get).mockResolvedValue({ has_cached_data: false } as never)
    const analysis = effectScope().run(() => usePatternAnalysis((url) => `${url}?source_id=a`))!
    await analysis.getCachedSummary()

    expect(analysis.reportTime.value?.error).toContain(text)
  })

  it('lets "Analyze" join a followed run without posting another', async () => {
    vi.useFakeTimers()
    let status = 'running'
    vi.mocked(fetchWithAuth).mockReset()
    vi.mocked(fetchWithAuth).mockImplementation(async () => answer({ status, result: report }))
    const analysis = await open({ status: 'success', result: report, latest_run: 'running', latest_task_id: 't3' })
    const joined = analysis.analyzePatterns(undefined)
    status = 'completed'
    await vi.advanceTimersByTimeAsync(10_000)

    expect(await joined).toBe(true)
    expect(vi.mocked(fetchWithAuth).mock.calls.some(([url]) => String(url).endsWith('/patterns/analyze'))).toBe(false)
    vi.useRealTimers()
  })

  const followed = async (status: string) => {
    vi.useFakeTimers()
    vi.mocked(fetchWithAuth).mockReset()
    vi.mocked(fetchWithAuth).mockImplementation(async () => answer({ status, task_id: 't5', result: report }))
    return open({ status: 'success', result: report, latest_run: 'running', latest_task_id: 't4' })
  }
  const posted = () => vi.mocked(fetchWithAuth).mock.calls.some(([url]) => String(url).endsWith('/patterns/analyze'))

  it.each([
    ['is not taken up', 'pending', TASK_PICKUP_MAX_MS, 'not taken up within 10 minutes'],
    ['runs past the wait', 'running', TASK_WAIT_MAX_MS, 'stopped waiting after 60 minutes'],
  ])('resolves false for "Analyze" on a followed run that %s', async (_case, status, limit, text) => {
    const analysis = await followed(status)
    const joined = analysis.analyzePatterns(undefined) // PatternAnalysis.vue emits nothing on false
    await vi.advanceTimersByTimeAsync(limit + 10_000)

    expect(await joined).toBe(false)
    expect(analysis.error.value).toContain(text)
    expect(posted()).toBe(false)
    vi.useRealTimers()
  })

  it.each([
    ['a sub-path', 'pkg', {}],
    ['a detector off', undefined, { enableRegex: false }],
  ])('posts "Analyze" of %s during a follow', async (_case, subPath, options) => {
    const analysis = await followed('running')
    let late = (_answer: Response) => {}
    vi.mocked(fetchWithAuth).mockImplementation(async (url) =>
      String(url).endsWith('/status/t4')
        ? new Promise<Response>((resolve) => { late = resolve })
        : answer({ status: 'running', task_id: 't5' }),
    )
    await vi.advanceTimersByTimeAsync(2500) // the followed run has been asked for
    void analysis.analyzePatterns(subPath, options)
    await vi.advanceTimersByTimeAsync(5000)
    late(answer({ status: 'completed', result: { ...report, duplicate_patterns: [] } }))
    await vi.advanceTimersByTimeAsync(5000)

    expect(posted()).toBe(true)
    expect(analysis.analyzing.value).toBe(true) // the late answer of the followed run ends nothing
    expect(analysis.duplicatePatterns.value).toEqual(report.duplicate_patterns)
    vi.useRealTimers()
  })

  it('drops what was said of the kept run once a new run sends findings', async () => {
    vi.mocked(apiClient.call).mockResolvedValue({ status: 'too_large' } as never)
    vi.mocked(apiClient.get).mockResolvedValue({ has_cached_data: false } as never)
    vi.useFakeTimers()
    vi.mocked(fetchWithAuth).mockImplementation(async () =>
      answer({ status: 'running', task_id: 't6', partial_results: { regex: [{ description: 'r' }] } }),
    )
    const analysis = effectScope().run(() => usePatternAnalysis((url) => `${url}?source_id=a`))!
    await analysis.getCachedSummary()
    expect(analysis.reportTime.value?.error).toContain('too large')
    void analysis.analyzePatterns(undefined)
    await vi.advanceTimersByTimeAsync(5000)

    expect(analysis.reportTime.value?.error).toBeUndefined()
    vi.useRealTimers()
  })
})
