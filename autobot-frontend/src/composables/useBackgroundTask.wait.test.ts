// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Issue #20491: a run that outlives the page's wait ends with an error that says so. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope } from 'vue'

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
})
