// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { clearStoredAuth } = vi.hoisted(() => ({ clearStoredAuth: vi.fn() }))

vi.mock('@/utils/authToken', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/utils/authToken')>()),
  readStoredAuthToken: () => 'live-jwt',
  clearStoredAuth,
}))

import { createPinia, setActivePinia } from 'pinia'
import { useUserStore } from '@/stores/useUserStore'
import '@/utils/ApiClient' // loaded up front, as in the running app, so the waits below do not include it
import { clearMediaTickets } from '../clearMediaTickets'

describe('clearMediaTickets', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  const ticketCalls = () => fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/transcriber/media-tickets'))

  beforeEach(() => {
    clearStoredAuth.mockClear()
    fetchMock = vi.fn().mockImplementation(async () => new Response(null, { status: 204 }))
    vi.stubGlobal('fetch', fetchMock)
    setActivePinia(createPinia())
  })
  afterEach(() => vi.unstubAllGlobals())

  it('runs on sign-out', async () => {
    useUserStore().logout()

    await vi.waitFor(() => expect(ticketCalls()).toHaveLength(1))
  })

  it('asks the server to drop the cookies, sending them, in a request that outlives the page', async () => {
    clearMediaTickets()

    await vi.waitFor(() => expect(ticketCalls()).toHaveLength(1))
    expect(ticketCalls()[0][1]).toMatchObject({ method: 'DELETE', credentials: 'include', keepalive: true })
  })

  it('a 401 does not start another sign-out', async () => {
    const reply = new Response(null, { status: 401 })
    const read = vi.spyOn(reply, 'json')
    fetchMock.mockImplementation(async () => reply)

    useUserStore().logout()

    await vi.waitFor(() => expect(read).toHaveBeenCalled()) // the error is built after the 401 policy had its turn
    expect(clearStoredAuth).not.toHaveBeenCalled()
    expect(ticketCalls()).toHaveLength(1)
  })
})
