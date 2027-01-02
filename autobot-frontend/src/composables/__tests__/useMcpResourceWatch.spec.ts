// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The open resource is followed on the channel the server names, and let go again (#24551). */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises } from '@vue/test-utils'

const call = vi.hoisted(() => vi.fn())
const stopEvents = vi.hoisted(() => vi.fn())
const subscribe = vi.hoisted(() => vi.fn(() => stopEvents))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ call }) }))
vi.mock('@/composables/useEventBus', () => ({ useEventBus: () => ({ subscribe }) }))
vi.mock('vue', async (original) => ({ ...(await original<typeof import('vue')>()), onUnmounted: vi.fn() }))

import { useMcpResourceWatch } from '../useMcpResourceWatch'

const URI = 'file:///srv/notes.txt'

describe('useMcpResourceWatch', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    call.mockResolvedValue({ channel: 'mcp:resource:abc' })
  })

  it('marks the resource changed on an event and on a resync', async () => {
    const { changed, watchResource } = useMcpResourceWatch()
    await watchResource('filesystem', URI)
    const [channel, onEvent, onResync] = subscribe.mock.calls[0] as unknown as [string, () => void, () => void]
    expect(channel).toBe('mcp:resource:abc')

    onEvent()
    expect(changed.value).toBe(true)
    changed.value = false
    onResync()
    expect(changed.value).toBe(true)
  })

  it('unsubscribes on both sides when the viewer closes', async () => {
    const { watchResource, unwatch } = useMcpResourceWatch()
    await watchResource('filesystem', URI)

    unwatch()
    await flushPromises()

    expect(stopEvents).toHaveBeenCalledTimes(1)
    const body = { uri: URI, session_id: expect.any(String) }
    expect(call).toHaveBeenNthCalledWith(1, 'post', '/api/filesystem/mcp/resources/subscribe', { body })
    expect(call).toHaveBeenLastCalledWith('post', '/api/filesystem/mcp/resources/unsubscribe', { body })
  })

  it('ends a subscription that is answered after the viewer closed', async () => {
    let answer: (reply: unknown) => void = () => {}
    call.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    const { watchResource, unwatch } = useMcpResourceWatch()
    const pending = watchResource('git', URI)

    unwatch()
    answer({ channel: 'mcp:resource:abc' })
    await pending

    expect(subscribe).not.toHaveBeenCalled()
    expect(call).toHaveBeenLastCalledWith('post', '/api/git/mcp/resources/unsubscribe', expect.anything())
  })

  it('does not follow a resource the server says sends no notices', async () => {
    call.mockResolvedValueOnce({ channel: 'mcp:resource:abc', notifications: false })
    const { watchResource } = useMcpResourceWatch()

    await watchResource('git', URI)

    expect(subscribe).not.toHaveBeenCalled()
    expect(call).toHaveBeenLastCalledWith('post', '/api/git/mcp/resources/unsubscribe', expect.anything())
  })

  it('ends a late reply with its own session id, not the one of the watch that followed', async () => {
    let answer: (reply: unknown) => void = () => {}
    call.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    const { watchResource } = useMcpResourceWatch()
    const first = watchResource('filesystem', URI)
    await watchResource('filesystem', URI)

    answer({ channel: 'mcp:resource:abc' })
    await first

    const ids = call.mock.calls.map((args) => (args[2] as { body: { session_id: string } }).body.session_id)
    expect(ids[1]).not.toBe(ids[0])
    expect(ids[2]).toBe(ids[0])
  })
})
