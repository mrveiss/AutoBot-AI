// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Issue #20491: a run that outlives the page's wait ends with an error that says so. */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, defineComponent, effectScope, ref } from 'vue'
import { mount } from '@vue/test-utils'

vi.mock('@/utils/ApiClient', () => ({ default: { post: vi.fn(async () => ({ task_id: 't1' })) } }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/config/AppConfig.js', () => ({
  default: { getServiceUrl: vi.fn(async () => 'http://backend.test'), getApiUrl: vi.fn(async () => 'http://backend.test/api') },
}))

import { loadLocaleMessages } from '@/i18n'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { TASK_PICKUP_MAX_MS, TASK_WAIT_MAX_MS } from '@/composables/taskWait'
import { useBackgroundTask } from '@/composables/useBackgroundTask'
import { useTaskLoader } from '@/composables/useTaskLoader'
import { useAnalyticsDataFetchers } from '@/composables/analytics/useAnalyticsDataFetchers'

const mockedFetch = vi.mocked(fetchWithAuth)
const answers = (status: string) =>
  mockedFetch.mockImplementation(async () => new Response(JSON.stringify({ task_id: 't1', status, progress: 10, result: {} })))

const startTask = () => effectScope().run(() => useBackgroundTask('/api/analytics/example'))!

// A sentence comes from the app's own instance, which starts with no texts.
beforeAll(() => loadLocaleMessages('en'))

describe('useBackgroundTask at the end of the wait (#20491)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    mockedFetch.mockReset()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('settles, stops running and says that the page stopped waiting', async () => {
    answers('running')
    const task = startTask()
    const outcome = task.start()
    await vi.advanceTimersByTimeAsync(TASK_WAIT_MAX_MS)

    expect(await outcome).toBe(false)
    expect(task.running.value).toBe(false)
    expect(task.error.value).toContain('stopped waiting after 60 minutes')
  })

  it('leaves a run that ends before that unchanged', async () => {
    answers('completed')
    const task = startTask()
    const outcome = task.start()
    await vi.advanceTimersByTimeAsync(TASK_WAIT_MAX_MS)

    expect(await outcome).toBe(true)
    expect(task.error.value).toBeNull()
  })
  it('follows a run that was going, starts none, and follows it once (#20491)', async () => {
    answers('completed')
    const task = startTask()
    const followed = task.follow('t9')
    await vi.advanceTimersByTimeAsync(TASK_WAIT_MAX_MS)

    expect(await followed).toBe(true)
    expect(String(mockedFetch.mock.calls[0][0])).toContain('/status/t9')
    expect(mockedFetch.mock.calls.some(([url]) => String(url).includes('/analyze'))).toBe(false)
    expect(await task.follow('t9')).toBe(false)
  })
})

describe('a followed run when the source changes (#20491)', () => {
  const page = () => {
    let task!: ReturnType<typeof useBackgroundTask>
    const wrapper = mount(defineComponent({ setup: () => { task = useBackgroundTask('/api/analytics/example'); return () => null } }))
    return { task, wrapper }
  }
  const polled = (id: string) => mockedFetch.mock.calls.filter(([url]) => String(url).endsWith(`/status/${id}`)).length

  beforeEach(() => {
    vi.useFakeTimers()
    mockedFetch.mockReset()
    answers('running')
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('lets the run of the source that was left go, and follows the one of the new source', async () => {
    const a = page()
    const followedA = a.task.follow('a1')
    await vi.advanceTimersByTimeAsync(5000)
    a.wrapper.unmount()
    const b = page()
    const followedB = b.task.follow('b1')
    answers('completed')
    const seen = polled('a1')
    await vi.advanceTimersByTimeAsync(10000)

    expect(await followedA).toBe(false)
    expect(polled('a1')).toBe(seen)
    expect(a.task.result.value).toBeNull()
    expect(await followedB).toBe(true)
    expect(await a.task.follow('a2')).toBe(false)
  })
})

describe('a run that nobody has taken up (#20491)', () => {
  /** What the status route says now: an HTTP status, or the task's state. */
  let state: number | string = 404
  const posts = () => mockedFetch.mock.calls.filter(([url]) => String(url).includes('/analyze')).length
  const serve = () =>
    mockedFetch.mockImplementation(async (url) => {
      if (String(url).includes('/analyze')) return new Response(JSON.stringify({ task_id: 't1', status: 'pending' }))
      if (typeof state === 'number') return new Response('', { status: state })
      return new Response(JSON.stringify({ status: state, result: { n: 1 } }))
    })

  beforeEach(() => {
    vi.useFakeTimers()
    mockedFetch.mockReset()
    state = 404
    serve()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it.each(['started', 'followed'])('shows a %s run that is taken up and finishes later', async (how) => {
    const task = startTask()
    const outcome = how === 'started' ? task.start() : task.follow('t1')
    await vi.advanceTimersByTimeAsync(60_000)
    state = 'completed'
    await vi.advanceTimersByTimeAsync(5000)

    expect(await outcome).toBe(true)
    expect(task.result.value).toEqual({ n: 1 })
    expect(task.error.value).toBeNull()
  })

  it('stops a started run at the pickup limit, says so, and can be started again', async () => {
    const task = startTask()
    const outcome = task.start()
    await vi.advanceTimersByTimeAsync(TASK_PICKUP_MAX_MS + 10_000)

    expect(await outcome).toBe(false)
    expect(task.running.value).toBe(false)
    expect(task.error.value).toContain('not taken up within 10 minutes')
    void task.start()
    await vi.advanceTimersByTimeAsync(5000)
    expect(posts()).toBe(2)
  })

  it('stops a followed run at the pickup limit without an error, and does not follow it again', async () => {
    const task = startTask()
    const followed = task.follow('t1')
    await vi.advanceTimersByTimeAsync(TASK_PICKUP_MAX_MS + 10_000)

    expect(await followed).toBe(true) // the caller reads the stored answer once more
    expect(task.running.value).toBe(false)
    expect(task.error.value).toBeNull()
    expect(await task.follow('t1')).toBe(false)
  })

  it.each([
    ['is never seen', 404, TASK_PICKUP_MAX_MS, 'not taken up within 10 minutes'],
    ['runs past the wait', 'running', TASK_WAIT_MAX_MS, 'stopped waiting after 60 minutes'],
  ])('ends a start that joined a followed run which %s as a started one', async (_case, answer, limit, text) => {
    state = answer
    const task = startTask()
    void task.follow('t1')
    const joined = task.start()
    await vi.advanceTimersByTimeAsync((limit as number) + 10_000)

    expect(await joined).toBe(false)
    expect(task.error.value).toContain(text)
    expect(posts()).toBe(0)
  })

  it('ends an unbroken "pending" answer at the pickup limit', async () => {
    state = 'pending'
    const task = startTask()
    const outcome = task.start()
    await vi.advanceTimersByTimeAsync(TASK_PICKUP_MAX_MS + 10_000)

    expect(await outcome).toBe(false)
    expect(task.error.value).toContain('not taken up within 10 minutes')
  })

  it('counts the pickup limit anew after another answer', async () => {
    state = 'pending'
    const task = startTask()
    void task.start()
    await vi.advanceTimersByTimeAsync(TASK_PICKUP_MAX_MS - 60_000)
    state = 'running'
    await vi.advanceTimersByTimeAsync(5000)
    state = 'pending'
    await vi.advanceTimersByTimeAsync(TASK_PICKUP_MAX_MS - 60_000)
    expect(task.running.value).toBe(true)
    await vi.advanceTimersByTimeAsync(120_000)

    expect(task.running.value).toBe(false)
    expect(task.error.value).toContain('not taken up within 10 minutes')
  })

  it('lets a load during a follow join it: nothing is posted, the result stays and then the new one shows', async () => {
    const loader = effectScope().run(() => useTaskLoader<number>('/api/analytics/example', (r) => r.n as number))!
    loader.data.value = 7
    state = 'running'
    void loader.follow('t1')
    const loaded = loader.load()
    await vi.advanceTimersByTimeAsync(5000)
    expect(loader.data.value).toBe(7)
    state = 'completed'
    await vi.advanceTimersByTimeAsync(5000)

    expect(await loaded).toBe(1)
    expect(posts()).toBe(0)
  })

  it('keeps the duplicate rows and posts nothing while their run is followed', async () => {
    const body = { status: 'success', duplicates: [{ file1: 'a.py', file2: 'b.py', similarity: 90, lines: 4 }] }
    mockedFetch.mockImplementation(async (url) => {
      if (String(url).includes('/duplicates/cached')) {
        return new Response(JSON.stringify({ ...body, latest_run: 'running', latest_task_id: 'd1' }))
      }
      return new Response(JSON.stringify({ status: state, result: body }))
    })
    state = 'running'
    const deps = {
      rootPath: ref('/repo'),
      sourceIdParam: computed(() => 'source_id=s1'),
      sourceIdQuery: computed(() => ({ source_id: 's1' })),
      withSourceId: (url: string) => `${url}?source_id=s1`,
      t: (key: string) => key,
      showToast: vi.fn(),
      notify: vi.fn(),
    } as unknown as Parameters<typeof useAnalyticsDataFetchers>[0]
    const page = effectScope().run(() => useAnalyticsDataFetchers(deps))!
    await page.loadCachedDuplicates()
    await vi.advanceTimersByTimeAsync(100)
    const scan = page.loadDuplicates()
    await vi.advanceTimersByTimeAsync(5000)
    expect(page.duplicateAnalysis.value).toHaveLength(1)
    state = 'completed'
    await vi.advanceTimersByTimeAsync(5000)
    await scan

    expect(page.duplicateAnalysis.value).toHaveLength(1)
    expect(posts()).toBe(0)
  })
})
