// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23803: a changed password signs the person out; a failed change reads as text.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const fetchWithAuth = vi.hoisted(() => vi.fn())
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import { useUserStore } from '../useUserStore'

const answer = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })

function signedIn() {
  const store = useUserStore()
  store.login({ id: '1', username: 'alice', preferences: store.preferences } as never, { token: 't', expiresIn: 3600 })
  store.persistToStorage()
  return store
}

beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
  fetchWithAuth.mockReset()
})

describe('useUserStore.changePassword (#23803)', () => {
  it('signs out, here and in storage, after a successful change', async () => {
    fetchWithAuth.mockResolvedValue(answer(200, { success: true }))
    const store = signedIn()
    expect(await store.changePassword('old', 'New12345')).toEqual({ success: true, message: '' })
    expect(store.isAuthenticated).toBe(false)
    expect(localStorage.getItem('autobot_auth')).toBeNull()
  })

  it.each([
    ['an object', { detail: { code: 'weak', message: 'Too common a password' } }, 'Too common a password'],
    ['a validation list', { detail: [{ msg: 'Too short' }] }, 'Too short'],
    ['an object with no sentence', { detail: { code: 'weak' } }, ''],
  ])('reads a detail that is %s as text', async (_name, body, message) => {
    fetchWithAuth.mockResolvedValue(answer(400, body))
    const store = signedIn()
    expect(await store.changePassword('old', 'New12345')).toEqual({ success: false, message, signedOut: false })
    expect(store.isAuthenticated).toBe(true)
  })

  it.each([
    [401, true],
    [200, false],
  ])('after a 503, a session the server answers %i for is signed out: %s', async (status, signedOut) => {
    fetchWithAuth.mockResolvedValueOnce(answer(503, { detail: 'maybe saved' })).mockResolvedValueOnce(answer(status, {}))
    const store = signedIn()
    expect(await store.changePassword('old', 'New12345')).toEqual({ success: false, message: 'maybe saved', signedOut })
    expect(store.isAuthenticated).toBe(!signedOut)
  })

  it.each([
    ['a wrong current password keeps', 200, false],
    ['a session ended elsewhere drops', 401, true],
  ])('after a 401, %s the session', async (_name, me, signedOut) => {
    fetchWithAuth.mockResolvedValueOnce(answer(401, { detail: 'no' })).mockResolvedValueOnce(answer(me, {}))
    const store = signedIn()
    expect(await store.changePassword('old', 'New12345')).toEqual({ success: false, message: 'no', signedOut })
    expect(fetchWithAuth.mock.calls[1][0]).toContain('/auth/me')
    expect(store.isAuthenticated).toBe(!signedOut)
  })

  /** A server that never answers: the request ends only when its signal aborts it. */
  const stalled = (_url: string, init?: RequestInit) =>
    new Promise<Response>((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
    })

  it('gives up on a change that gets no answer, as a network error', async () => {
    vi.useFakeTimers()
    fetchWithAuth.mockImplementation(stalled)
    const result = signedIn().changePassword('old', 'New12345')
    await vi.advanceTimersByTimeAsync(30_000)
    expect(await result).toEqual({ success: false, message: '', network: true })
    vi.useRealTimers()
  })

  it('keeps the session when the check after a 401 gets no answer', async () => {
    vi.useFakeTimers()
    fetchWithAuth.mockResolvedValueOnce(answer(401, { detail: 'no' })).mockImplementationOnce(stalled)
    const store = signedIn()
    const result = store.changePassword('old', 'New12345')
    await vi.advanceTimersByTimeAsync(5_000)
    expect(await result).toEqual({ success: false, message: 'no', signedOut: false })
    expect(store.isAuthenticated).toBe(true)
    vi.useRealTimers()
  })

  it('marks a request that never arrived', async () => {
    fetchWithAuth.mockRejectedValue(new TypeError('offline'))
    expect(await signedIn().changePassword('old', 'New12345')).toEqual({ success: false, message: '', network: true })
  })
})
