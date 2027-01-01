// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #24385: a 403 on the voice list is the missing speak right; any other failure is not.

import { describe, it, expect, vi } from 'vitest'
import { ref } from 'vue'

const fetchVoices = vi.fn()

vi.mock('@autobot/ui', () => ({ useToast: () => ({ showToast: vi.fn() }) }))
vi.mock('@/composables/useVoiceProfiles', () => ({ useVoiceProfiles: () => ({ voices: ref([]), fetchVoices }) }))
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
})
