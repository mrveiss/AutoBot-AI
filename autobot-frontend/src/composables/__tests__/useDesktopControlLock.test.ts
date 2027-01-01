// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Unit tests for useDesktopControlLock (#12002, #11506 T1).
 *
 * Covers: acquire (takeControl) / release call the correct endpoints,
 * isMine reflects the current user vs. lock owner, refreshStatus updates
 * state, and failures surface via the `error` ref without throwing.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { effectScope, nextTick, ref } from 'vue'
import { flushPromises } from '@vue/test-utils'
import { HttpError } from '@autobot/ui'

const mockGet = vi.fn(async (..._args: unknown[]) => ({}))
const mockPost = vi.fn(async (..._args: unknown[]) => ({}))

// The composable uses the typed `call`; route each (method, contract path, options) to the two mocks.
vi.mock('@/utils/ApiClient', () => ({
  default: {
    call: (method: string, path: string, opts: unknown) =>
      method === 'get' ? mockGet(path, opts) : mockPost(path, opts)
  }
}))

import { useDesktopControlLock } from '../useDesktopControlLock'
import { useUserStore } from '@/stores/useUserStore'

function fakeState(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    success: true,
    session_id: 'host-1',
    owner: null,
    human_active: false,
    message: 'Agent has control',
    ...overrides
  }
}

describe('useDesktopControlLock', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    mockGet.mockReset()
    mockPost.mockReset()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('switching the host retargets the lock and resets the old host state (#22191)', async () => {
    const host = ref('host-1')
    mockGet.mockResolvedValue(fakeState({ owner: 'alice', human_active: true }))
    const scope = effectScope()
    const lock = scope.run(() => useDesktopControlLock(host))!
    await lock.refreshStatus()
    expect(lock.humanActive.value).toBe(true)
    mockGet.mockResolvedValue(fakeState({ session_id: 'host-2' }))
    host.value = 'host-2'
    await nextTick()
    await flushPromises()
    expect(lock.humanActive.value).toBe(false)
    expect(mockGet).toHaveBeenLastCalledWith('/api/vnc-proxy/{vnc_type}/control/status', {
      path: { vnc_type: 'desktop' },
      query: { session_id: 'host-2' }
    })
    mockPost.mockResolvedValue(fakeState({ owner: 'alice', human_active: true }))
    await lock.takeControl()
    expect(mockPost).toHaveBeenLastCalledWith('/api/vnc-proxy/{vnc_type}/control/acquire', {
      path: { vnc_type: 'desktop' },
      body: { session_id: 'host-2' }
    })
    scope.stop()
  })

  it('releases the OLD host lock, with the old id, when the host switches (#22191)', async () => {
    const host = ref('host-1')
    const store = useUserStore()
    store.currentUser = { username: 'alice' } as never
    mockGet.mockResolvedValue(fakeState({ owner: 'alice', human_active: true }))
    const scope = effectScope()
    const lock = scope.run(() => useDesktopControlLock(host))!
    await lock.refreshStatus()
    expect(lock.isMine.value).toBe(true)
    mockPost.mockResolvedValue(fakeState())
    mockGet.mockResolvedValue(fakeState({ session_id: 'host-2' }))
    host.value = 'host-2'
    await nextTick()
    await flushPromises()
    expect(mockPost).toHaveBeenCalledWith('/api/vnc-proxy/{vnc_type}/control/release', {
      path: { vnc_type: 'desktop' },
      body: { session_id: 'host-1' }
    })
    scope.stop()
  })

  it('releases an old-host acquisition that completes after the selection changed', async () => {
    const host = ref('host-1')
    const scope = effectScope()
    const lock = scope.run(() => useDesktopControlLock(host))!
    let grant: (v: unknown) => void = () => {}
    mockPost.mockImplementationOnce(() => new Promise((resolve) => { grant = resolve }))
    mockGet.mockResolvedValue(fakeState({ session_id: 'host-2' }))
    const pending = lock.takeControl()
    host.value = 'host-2'
    await nextTick()
    mockPost.mockResolvedValue(fakeState())
    grant(fakeState({ owner: 'alice', human_active: true }))
    expect(await pending).toBeNull()
    expect(mockPost).toHaveBeenLastCalledWith('/api/vnc-proxy/{vnc_type}/control/release', {
      path: { vnc_type: 'desktop' },
      body: { session_id: 'host-1' }
    })
    expect(lock.humanActive.value).toBe(false)
    scope.stop()
  })

  it('ignores a status response from a previous selection, including A -> B -> A', async () => {
    const host = ref('host-1')
    const store = useUserStore()
    store.currentUser = { username: 'alice' } as never
    const scope = effectScope()
    const lock = scope.run(() => useDesktopControlLock(host))!
    let answer: (v: unknown) => void = () => {}
    mockGet.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve }))
    const stale = lock.refreshStatus()
    mockGet.mockResolvedValue(fakeState())
    host.value = 'host-2'
    await nextTick()
    host.value = 'host-1'
    await nextTick()
    await flushPromises()
    answer(fakeState({ owner: 'alice', human_active: true }))
    expect(await stale).toBeNull()
    expect(lock.humanActive.value).toBe(false)
    expect(lock.error.value).toBeNull()
    scope.stop()
  })

  it('makes no request without a selected host id (#22145)', async () => {
    const { refreshStatus, takeControl } = useDesktopControlLock('')
    expect(await refreshStatus()).toBeNull()
    expect(await takeControl()).toBeNull()
    expect(mockGet).not.toHaveBeenCalled()
    expect(mockPost).not.toHaveBeenCalled()
  })

  it('starts with no owner and human_active false', () => {
    const { owner, humanActive, isMine } = useDesktopControlLock('host-1')
    expect(owner.value).toBeNull()
    expect(humanActive.value).toBe(false)
    expect(isMine.value).toBe(false)
  })

  it('refreshStatus populates owner/humanActive from GET /control/status', async () => {
    mockGet.mockResolvedValueOnce(fakeState({ owner: 'alice', human_active: true }))

    const scope = effectScope()
    await scope.run(async () => {
      const { owner, humanActive, refreshStatus } = useDesktopControlLock('host-1')
      await refreshStatus()
      expect(owner.value).toBe('alice')
      expect(humanActive.value).toBe(true)
    })
    scope.stop()

    expect(mockGet).toHaveBeenCalledWith('/api/vnc-proxy/{vnc_type}/control/status', {
      path: { vnc_type: 'desktop' },
      query: { session_id: 'host-1' }
    })
  })

  it('takeControl calls POST /control/acquire and sets isMine when owner matches current user', async () => {
    const userStore = useUserStore()
    userStore.currentUser = {
      id: 'u1',
      username: 'alice',
      displayName: 'Alice',
      role: 'user',
      preferences: userStore.currentUser?.preferences as never,
      createdAt: new Date()
    } as never

    mockPost.mockResolvedValueOnce(fakeState({ owner: 'alice', human_active: true }))

    const scope = effectScope()
    await scope.run(async () => {
      const { takeControl, isMine, humanActive } = useDesktopControlLock('host-1')
      const result = await takeControl()

      expect(result?.success).toBe(true)
      expect(humanActive.value).toBe(true)
      expect(isMine.value).toBe(true)
    })
    scope.stop()

    expect(mockPost).toHaveBeenCalledWith('/api/vnc-proxy/{vnc_type}/control/acquire', {
      path: { vnc_type: 'desktop' },
      body: { session_id: 'host-1' }
    })
  })

  it('isMine is false when a different user holds the lock', async () => {
    const userStore = useUserStore()
    userStore.currentUser = { id: 'u1', username: 'alice' } as never

    mockPost.mockResolvedValueOnce(fakeState({ owner: 'bob', human_active: true }))

    const scope = effectScope()
    await scope.run(async () => {
      const { takeControl, isMine } = useDesktopControlLock('host-1')
      await takeControl()
      expect(isMine.value).toBe(false)
    })
    scope.stop()
  })

  it('releaseControl calls POST /control/release and clears owner', async () => {
    mockPost.mockResolvedValueOnce(fakeState())

    const scope = effectScope()
    await scope.run(async () => {
      const { releaseControl, owner, humanActive } = useDesktopControlLock('host-1')
      const result = await releaseControl()

      expect(result?.success).toBe(true)
      expect(owner.value).toBeNull()
      expect(humanActive.value).toBe(false)
    })
    scope.stop()

    expect(mockPost).toHaveBeenCalledWith('/api/vnc-proxy/{vnc_type}/control/release', {
      path: { vnc_type: 'desktop' },
      body: { session_id: 'host-1' }
    })
  })

  it('surfaces a denied release without throwing', async () => {
    mockPost.mockResolvedValueOnce(
      fakeState({ success: false, owner: 'alice', human_active: true, message: 'Control lock is held by another user' })
    )

    const scope = effectScope()
    await scope.run(async () => {
      const { releaseControl, error } = useDesktopControlLock('host-1')
      const result = await releaseControl()

      expect(result?.success).toBe(false)
      expect(error.value).toContain('held by another user')
    })
    scope.stop()
  })

  it('acquire failure (e.g. network error) sets error and does not throw', async () => {
    mockPost.mockRejectedValueOnce(new Error('network down'))

    const scope = effectScope()
    await scope.run(async () => {
      const { takeControl, error } = useDesktopControlLock('host-1')
      const result = await takeControl()

      expect(result).toBeNull()
      expect(error.value).toBe('network down')
    })
    scope.stop()
  })

  it.each([['admin', true], ['operator', true], ['user', false]])(
    'offers the lock to a %s only if the role may open the desktop: %s',
    (role, expected) => {
      useUserStore().currentUser = { username: 'alice', role } as never
      const scope = effectScope()
      expect(scope.run(() => useDesktopControlLock('host-1'))!.mayControl.value).toBe(expected)
      scope.stop()
    }
  )

  describe('what a lock request names (#22311, #22312)', () => {
    const named = () => ({ chat_id: 'chat-a', node_id: 'node-a' })
    const refused = (status: number, code: string) => new HttpError(status, 'refused', { detail: { code } })

    it('names the chat and node to take control, and only the chat to hand it back', async () => {
      mockPost.mockResolvedValue(fakeState())
      const lock = useDesktopControlLock('host-1', 'desktop', named)
      await lock.takeControl()
      await lock.releaseControl()
      expect(mockPost.mock.calls[0][1]).toMatchObject({ query: { chat_id: 'chat-a', node_id: 'node-a' } })
      expect((mockPost.mock.calls[1][1] as { query: unknown }).query).toEqual({ chat_id: 'chat-a' })
    })

    it('asks for a reconnect when taking control is refused because the desktop moved', async () => {
      const onMoved = vi.fn()
      mockPost.mockRejectedValueOnce(refused(409, 'desktop_moved'))
      await useDesktopControlLock('host-1', 'desktop', named, onMoved).takeControl()
      expect(onMoved).toHaveBeenCalledTimes(1)
    })

    it('hands back a lock granted after the component is gone, and starts no heartbeat', async () => {
      vi.useFakeTimers()
      let grant: (v: unknown) => void = () => {}
      mockPost.mockImplementationOnce(() => new Promise((resolve) => { grant = resolve }))
      mockPost.mockResolvedValue(fakeState())
      const scope = effectScope()
      const lock = scope.run(() => useDesktopControlLock('host-1'))!
      const pending = lock.takeControl()
      scope.stop()
      grant(fakeState({ owner: 'alice', human_active: true }))
      expect(await pending).toBeNull()
      expect(mockPost.mock.calls[1][0]).toBe('/api/vnc-proxy/{vnc_type}/control/release')
      await vi.advanceTimersByTimeAsync(120000)
      expect(mockPost).toHaveBeenCalledTimes(2)
      vi.useRealTimers()
    })

    it('stops a heartbeat the backend refuses', async () => {
      vi.useFakeTimers()
      useUserStore().currentUser = { username: 'alice' } as never
      mockGet.mockResolvedValue(fakeState({ owner: 'alice', human_active: true }))
      mockPost.mockRejectedValue(refused(403, 'forbidden'))
      const scope = effectScope()
      await scope.run(() => useDesktopControlLock('host-1'))!.refreshStatus()
      await vi.advanceTimersByTimeAsync(120000)
      expect(mockPost).toHaveBeenCalledTimes(1)
      scope.stop()
      vi.useRealTimers()
    })

    it('keeps the lock taken again while a heartbeat from before the release was in flight', async () => {
      vi.useFakeTimers()
      useUserStore().currentUser = { username: 'alice' } as never
      const held = fakeState({ owner: 'alice', human_active: true })
      let answer: (v: unknown) => void = () => {}
      mockPost.mockResolvedValue(held)
      const scope = effectScope()
      const lock = scope.run(() => useDesktopControlLock('host-1'))!
      await lock.takeControl()
      mockPost.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve }))
      await vi.advanceTimersByTimeAsync(30000)
      await lock.releaseControl()
      await lock.takeControl()
      answer(held)
      await flushPromises()
      expect(mockPost).toHaveBeenCalledTimes(4) // take, heartbeat, release, take: no hand-back after them
      scope.stop()
      vi.useRealTimers()
    })

    it('stops saying the lock is held once a refused heartbeat has let it run out', async () => {
      vi.useFakeTimers()
      useUserStore().currentUser = { username: 'alice' } as never
      const held = fakeState({ owner: 'alice', human_active: true })
      mockGet.mockResolvedValueOnce(held).mockResolvedValueOnce(held).mockResolvedValue(fakeState())
      mockPost.mockRejectedValue(refused(403, 'forbidden'))
      const scope = effectScope()
      const lock = scope.run(() => useDesktopControlLock('host-1'))!
      await lock.refreshStatus()
      await vi.advanceTimersByTimeAsync(60000)
      expect(lock.humanActive.value).toBe(false)
      expect(mockPost).toHaveBeenCalledTimes(1)
      scope.stop()
      vi.useRealTimers()
    })
  })

  describe('heartbeat (#12002 review fixes)', () => {
    // Mirrors the composable's private HEARTBEAT_INTERVAL_MS.
    const HEARTBEAT_INTERVAL_MS = 30000

    beforeEach(() => {
      vi.useFakeTimers()
    })

    afterEach(() => {
      vi.useRealTimers()
    })

    it('refreshStatus resumes the heartbeat when we already own the lock (remount)', async () => {
      const userStore = useUserStore()
      userStore.currentUser = { id: 'u1', username: 'alice' } as never

      mockGet.mockResolvedValueOnce(fakeState({ owner: 'alice', human_active: true }))
      mockPost.mockResolvedValue(fakeState({ owner: 'alice', human_active: true }))

      const scope = effectScope()
      await scope.run(async () => {
        const { refreshStatus } = useDesktopControlLock('host-1')
        await refreshStatus()

        expect(mockPost).not.toHaveBeenCalled()

        await vi.advanceTimersByTimeAsync(HEARTBEAT_INTERVAL_MS)

        expect(mockPost).toHaveBeenCalledWith('/api/vnc-proxy/{vnc_type}/control/acquire', {
      path: { vnc_type: 'desktop' },
      body: { session_id: 'host-1' }
    })
      })
      scope.stop()
    })

    it('refreshStatus does NOT start a heartbeat when a different user holds the lock', async () => {
      const userStore = useUserStore()
      userStore.currentUser = { id: 'u1', username: 'alice' } as never

      mockGet.mockResolvedValueOnce(fakeState({ owner: 'bob', human_active: true }))

      const scope = effectScope()
      await scope.run(async () => {
        const { refreshStatus } = useDesktopControlLock('host-1')
        await refreshStatus()

        await vi.advanceTimersByTimeAsync(HEARTBEAT_INTERVAL_MS * 2)
        expect(mockPost).not.toHaveBeenCalled()
      })
      scope.stop()
    })

    it('silent heartbeat re-acquire never toggles loading (no button flicker/disable)', async () => {
      const userStore = useUserStore()
      userStore.currentUser = { id: 'u1', username: 'alice' } as never

      mockGet.mockResolvedValueOnce(fakeState({ owner: 'alice', human_active: true }))

      let resolveHeartbeatPost: (value: unknown) => void = () => {}
      mockPost.mockImplementation(
        () =>
          new Promise((resolve) => {
            resolveHeartbeatPost = resolve
          })
      )

      const scope = effectScope()
      await scope.run(async () => {
        const { refreshStatus, loading } = useDesktopControlLock('host-1')
        await refreshStatus()

        await vi.advanceTimersByTimeAsync(HEARTBEAT_INTERVAL_MS)
        // Heartbeat POST is now in-flight (pending promise) -- loading must
        // stay false throughout (#12002 review nit).
        expect(loading.value).toBe(false)

        resolveHeartbeatPost(fakeState({ owner: 'alice', human_active: true }))
        await vi.advanceTimersByTimeAsync(0)
        expect(loading.value).toBe(false)
      })
      scope.stop()
    })

    it('scope disposal stops the resumed heartbeat', async () => {
      const userStore = useUserStore()
      userStore.currentUser = { id: 'u1', username: 'alice' } as never

      mockGet.mockResolvedValueOnce(fakeState({ owner: 'alice', human_active: true }))
      mockPost.mockResolvedValue(fakeState({ owner: 'alice', human_active: true }))

      const scope = effectScope()
      await scope.run(async () => {
        const { refreshStatus } = useDesktopControlLock('host-1')
        await refreshStatus()
      })
      scope.stop()

      await vi.advanceTimersByTimeAsync(HEARTBEAT_INTERVAL_MS * 3)
      expect(mockPost).not.toHaveBeenCalled()
    })

    it('takeControl still uses a non-silent acquire (loading toggles for the explicit user action)', async () => {
      mockPost.mockResolvedValueOnce(fakeState({ owner: 'alice', human_active: true }))

      const scope = effectScope()
      await scope.run(async () => {
        const { takeControl, loading } = useDesktopControlLock('host-1')
        const promise = takeControl()
        expect(loading.value).toBe(true)
        await promise
        expect(loading.value).toBe(false)
      })
      scope.stop()
    })
  })
})
