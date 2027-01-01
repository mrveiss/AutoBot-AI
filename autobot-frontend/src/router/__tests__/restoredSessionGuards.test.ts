// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #19833: the real router.beforeEach, driven with a session that exists only on
// the backend (nothing in storage, so `checkAuthFromBackend()` restores it). The
// permission, role and onboarding gates must still run on that restored session;
// a bare `return` after the restore skipped all of them (fail open).

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const meResponse = vi.hoisted(() => ({ role: 'operator', presetApplied: true }))

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get: vi.fn().mockResolvedValue([]) }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), info: vi.fn(), warn: vi.fn(), debug: vi.fn() }),
}))
vi.mock('@/utils/fetchWithAuth', () => ({
  getAuthToken: () => null,
  fetchWithAuth: vi.fn(async (url: string) => {
    const body = String(url).endsWith('/auth/me')
      ? { authenticated: true, username: 'restored', role: meResponse.role }
      : { preset_applied: meResponse.presetApplied }
    return { ok: true, json: async () => body }
  }),
}))

import router from '@/router'
import { useUserStore, type UserProfile } from '@/stores/useUserStore'
import { fetchWithAuth } from '@/utils/fetchWithAuth'

async function visitAs(role: string, path: string, presetApplied = true): Promise<string> {
  meResponse.role = role
  meResponse.presetApplied = presetApplied
  await router.push('/login').catch(() => undefined)
  await router.push(path).catch(() => undefined)
  return router.currentRoute.value.path
}

// Cold lazy-component imports of the real route table can exceed the 10s default.
describe('router.beforeEach on a session restored from the backend (#19833)', { timeout: 60_000 }, () => {
  beforeEach(async () => {
    localStorage.clear()
    sessionStorage.clear()
    setActivePinia(createPinia())
    vi.mocked(fetchWithAuth).mockClear()
  })

  it('denies a non-admin restored session an meta.admin route', async () => {
    // #20631: the /admin section itself requires an admin, so an operator is refused at the section.
    expect(await visitAs('operator', '/admin/users')).toBe('/permission-denied')
  })

  it('lets an administrative restored session reach the same route', async () => {
    expect(await visitAs('admin', '/admin/users')).toBe('/admin/users')
  })

  it('redirects a restored session with onboarding pending to /onboarding', async () => {
    expect(await visitAs('admin', '/chat', false)).toBe('/onboarding')
  })

  it('does not trap a restored session on /onboarding or loop', async () => {
    expect(await visitAs('admin', '/onboarding', false)).toBe('/onboarding')
    const statusCalls = vi.mocked(fetchWithAuth).mock.calls.filter(([u]) =>
      String(u).includes('/api/onboarding/status'),
    )
    expect(statusCalls.length).toBeLessThanOrEqual(1)
  })
})

describe('router.beforeEach on the login page (#21941)', { timeout: 60_000 }, () => {
  const alice = { id: 'u', username: 'alice', displayName: 'Alice', role: 'user' } as UserProfile

  /** Alice signs in for a minute and stands on the home page. */
  beforeEach(async () => {
    localStorage.clear()
    sessionStorage.clear()
    setActivePinia(createPinia())
    vi.useFakeTimers({ toFake: ['Date'] })
    meResponse.presetApplied = true
    useUserStore().login(alice, { token: 't', expiresIn: 60 })
    await router.push('/home').catch(() => undefined)
    expect(router.currentRoute.value.path).toBe('/home')
  }, 60_000) // loads the home page's components, as the timeout above allows for
  afterEach(() => {
    vi.useRealTimers()
  })

  it.each(['/login', '/login?redirect=https%3A%2F%2Fevil.example', '/login?redirect=%2F%2Fevil.example'])(
    'sends a person who is signed in from %s to the home page',
    async (address) => {
      await router.push(address).catch(() => undefined)
      expect(router.currentRoute.value.fullPath).toBe('/home')
      expect(useUserStore().isAuthenticated).toBe(true)
    },
  )

  it('sends a person who is signed in on to the page the login address names (#14080)', async () => {
    await router.push('/login?redirect=%2Fhome%3Fview%3Dlist').catch(() => undefined)
    expect(router.currentRoute.value.fullPath).toBe('/home?view=list')
  })

  it('remembers the page when the session ran out before a navigation (#14080)', async () => {
    vi.setSystemTime(Date.now() + 120_000)
    await router.push('/home?view=list').catch(() => undefined)
    expect(router.currentRoute.value.name).toBe('login')
    expect(router.currentRoute.value.query.redirect).toBe('/home?view=list')
  })

  it('names no page when the session ran out before a visit to the root (#14080)', async () => {
    await router.push('/about').catch(() => undefined)
    vi.setSystemTime(Date.now() + 120_000)
    await router.push('/').catch(() => undefined)
    expect(router.currentRoute.value.fullPath).toBe('/login')
  })

  it('opens for a person whose token ran out while the page was open, and ends that session', async () => {
    vi.setSystemTime(Date.now() + 61_000)
    await router.push('/login').catch(() => undefined)
    expect(router.currentRoute.value.path).toBe('/login')
    expect(useUserStore().isAuthenticated).toBe(false)
  })
})
