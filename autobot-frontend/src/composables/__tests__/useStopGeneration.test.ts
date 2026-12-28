// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #17829: a reply that is streaming can be stopped. Stop cancels the turn server-side (POST .../turn/cancel,
 * #17273). The button that calls it is the composer's Send button (#22202): see ChatInput.spec.ts.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

const { post } = vi.hoisted(() => ({ post: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { post } }))

import { useStopGeneration } from '../useStopGeneration'
import { useChatStore } from '@/stores/useChatStore'

beforeEach(() => {
  setActivePinia(createPinia())
  post.mockReset().mockResolvedValue({ success: true, data: { status: 'cancelled' } })
})

describe('useStopGeneration (#17829)', () => {
  it('cancels the current session turn on the server', async () => {
    const sessionId = useChatStore().createNewSession('t', 'session-17829')
    const { stop, stopping, failed } = useStopGeneration()
    const asked = stop()
    expect(stopping.value).toBe(true)
    expect(await asked).toBe(true)
    expect(post).toHaveBeenCalledTimes(1)
    expect(post.mock.calls[0][0]).toMatch(new RegExp(`/chat/sessions/${sessionId}/turn/cancel$`))
    expect([stopping.value, failed.value]).toEqual([false, false])
  })

  it('asks once while a request is under way, and nothing without a chat', async () => {
    const { stop } = useStopGeneration()
    expect(await stop()).toBe(false)
    expect(post).not.toHaveBeenCalled()
    useChatStore().createNewSession('t', 'session-1')
    const first = stop()
    expect(await stop()).toBe(false)
    await first
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('says so when the stop request fails', async () => {
    post.mockRejectedValue(new Error('HTTP 500'))
    useChatStore().createNewSession('t', 'session-fail')
    const { stop, failed } = useStopGeneration()
    expect(await stop()).toBe(false)
    expect(failed.value).toBe(true)
  })

  it.each([
    ['the reply ends', () => useChatStore().setTyping(false)],
    ['another chat opens', () => useChatStore().createNewSession('t', 'session-other')],
  ])('forgets the failure when %s: it is about that one reply', async (_when, happen) => {
    post.mockRejectedValue(new Error('HTTP 500'))
    useChatStore().createNewSession('t', 'session-fail')
    useChatStore().setTyping(true)
    const { stop, failed } = useStopGeneration()
    await stop()
    expect(failed.value).toBe(true)
    happen()
    await nextTick()
    expect(failed.value).toBe(false)
  })
})
