// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Issue #20491: a run that outlives the page's wait ends with an error that says so. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, effectScope } from 'vue'
import { mount } from '@vue/test-utils'

vi.mock('@/utils/ApiClient', () => ({ default: { post: vi.fn(async () => ({ task_id: 't1' })) } }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getServiceUrl: vi.fn(async () => 'http://backend.test') } }))

import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { TASK_WAIT_MAX_MS } from '@/composables/taskWait'
import { useBackgroundTask } from '@/composables/useBackgroundTask'

const mockedFetch = vi.mocked(fetchWithAuth)
const answers = (status: string) =>
  mockedFetch.mockImplementation(async () => new Response(JSON.stringify({ status, progress: 10, result: {} })))

const startTask = () => effectScope().run(() => useBackgroundTask('/api/analytics/example'))!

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
