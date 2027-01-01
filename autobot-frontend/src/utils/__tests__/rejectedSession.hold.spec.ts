// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23803: while the app ends a session itself, no 401 reloads the page; holds do not release each other.
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

const { clearStoredAuth } = vi.hoisted(() => ({ clearStoredAuth: vi.fn() }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ logout: vi.fn() }) }))
vi.mock('@/utils/authToken', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/utils/authToken')>()),
  clearStoredAuth,
}))

import { ChatRepository } from '@/models/repositories/ChatRepository'
import { forgetRejectedSession, holdSessionRedirect, isSessionRedirectHeld } from '@/utils/rejectedSession'

const originalLocation = window.location
const chat401 = () =>
  (new ChatRepository() as unknown as { _redirectOnUnauthorized(e: unknown): void })._redirectOnUnauthorized({
    response: { status: 401 },
  })

beforeEach(() => {
  clearStoredAuth.mockClear()
  Object.defineProperty(window, 'location', { configurable: true, value: { pathname: '/chat', href: '' } })
})

afterEach(() => {
  Object.defineProperty(window, 'location', { configurable: true, value: originalLocation })
})

describe('session redirect hold (#23803)', () => {
  it('stops the chat redirect and the forgetting, and lets both through afterwards', async () => {
    const release = holdSessionRedirect()
    chat401()
    forgetRejectedSession()
    expect(window.location.href).toBe('')
    expect(clearStoredAuth).not.toHaveBeenCalled()
    release()
    chat401()
    expect(window.location.href).toBe('/login?redirect=%2Fchat')
    await vi.dynamicImportSettled()
  })

  it('stays held until every hold is released, however often one releases', () => {
    const first = holdSessionRedirect()
    const second = holdSessionRedirect()
    first()
    first()
    expect(isSessionRedirectHeld()).toBe(true)
    second()
    expect(isSessionRedirectHeld()).toBe(false)
  })
})
