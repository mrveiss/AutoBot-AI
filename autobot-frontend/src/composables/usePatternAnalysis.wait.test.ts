// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Issue #20491: a pattern analysis that outlives the page's wait ends with an error that says so. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope } from 'vue'

vi.mock('@/utils/ApiClient', () => ({ default: { get: vi.fn() } }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getServiceUrl: vi.fn(async () => 'http://backend.test') } }))

import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { TASK_WAIT_MAX_MS } from '@/composables/taskWait'
import { usePatternAnalysis } from '@/composables/usePatternAnalysis'

const answer = (body: unknown) => new Response(JSON.stringify(body))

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
