// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #24385: a 403 on the voice list is the missing speak right; any other failure is not.

import { describe, it, expect, vi } from 'vitest'
import { ref } from 'vue'

const fetchVoices = vi.fn()
let token = 'first'

vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  useToast: () => ({ showToast: vi.fn() }),
}))
vi.mock('@/composables/useVoiceProfiles', () => ({ useVoiceProfiles: () => ({ voices: ref([]), fetchVoices }) }))
vi.mock('@/utils/buildAuthenticatedWsUrl', () => ({ buildAuthenticatedWsSubprotocols: () => ['bearer', token] }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), warn: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import { hasVoicesAvailable } from '../voiceOutputNotices'

describe('hasVoicesAvailable: a refused voice list', () => {
  it.each([
    [403, 1],
    [500, 0],
  ])('answers a %i by reporting a refusal %i time(s)', async (status, times) => {
    fetchVoices.mockResolvedValue({ ok: false, aborted: false, error: new Error(`fetchVoices returned ${status}`) })
    const onRefused = vi.fn()

    expect(await hasVoicesAvailable(onRefused)).toBe(false)
    expect(onRefused).toHaveBeenCalledTimes(times)
  })

  it('asks again for another sign-in, and shares one request within a sign-in', async () => {
    const refusal = { ok: false, aborted: false, error: new Error('fetchVoices returned 403') }
    const answers: ((outcome: unknown) => void)[] = []
    fetchVoices.mockClear()
    fetchVoices.mockImplementation(() => new Promise((resolve) => answers.push(resolve)))
    const earlier = vi.fn()
    const present = vi.fn()

    const checks = [hasVoicesAvailable(earlier), hasVoicesAvailable(earlier)]
    expect(fetchVoices).toHaveBeenCalledTimes(1)
    token = 'second'
    checks.push(hasVoicesAvailable(present))
    expect(fetchVoices).toHaveBeenCalledTimes(2)
    answers[0](refusal)
    answers[1]({ ok: false, aborted: true })
    await Promise.all(checks)

    expect(earlier).toHaveBeenCalledTimes(2)
    expect(present).not.toHaveBeenCalled()
  })
})
