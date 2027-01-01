// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect, vi, beforeEach } from 'vitest'

const limit = vi.hoisted(() => ({ chars: null as number | null, shortened: vi.fn() }))
vi.mock('@/composables/voiceTextLimit', () => ({ speechTextLimit: async () => limit.chars }))
vi.mock('@/composables/voiceOutputNotices', () => ({ notifyReplyShortened: limit.shortened }))

import { speechBudget } from '../voiceReplyText'

describe('speechBudget (#24405): a streamed reply is read up to the text limit', () => {
  beforeEach(() => {
    limit.chars = null
    limit.shortened.mockClear()
  })

  it('lets everything through while the server has not said its limit', async () => {
    const fit = speechBudget()
    expect(await fit('x'.repeat(5000))).toHaveLength(5000)
    expect(limit.shortened).not.toHaveBeenCalled()
  })

  it('counts the sentences together, stops at the one that does not fit and says so once', async () => {
    limit.chars = 25
    const fit = speechBudget()
    expect(await fit('Ten chars.')).toBe('Ten chars.')
    expect(await fit('Ten chars.')).toBe('Ten chars.')
    expect(await fit('Ten chars.')).toBe('')
    expect(await fit('No.')).toBe('') // nothing after a cut, however short
    expect(limit.shortened).toHaveBeenCalledTimes(1)
  })

  it('cuts a first sentence that is longer than the limit', async () => {
    limit.chars = 10
    const fit = speechBudget()
    const beginning = await fit('One two three four five.')
    expect(beginning.length).toBeGreaterThan(0)
    expect(beginning.length).toBeLessThanOrEqual(10)
    expect(limit.shortened).toHaveBeenCalledTimes(1)
  })
})
