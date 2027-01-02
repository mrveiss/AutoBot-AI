// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #24383: the screens on which the server answers administrators only are neither offered nor opened to
// anybody else. Drives the real route table and `router.beforeEach`. That no screen left open to everybody
// is refused every call is computed from the backend by repo_tests/platform_surface_in_user_app_17812_test.py.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get: vi.fn().mockResolvedValue([]) }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ error: vi.fn(), info: vi.fn(), warn: vi.fn(), debug: vi.fn() }),
}))
vi.mock('@/utils/fetchWithAuth', () => ({
  getAuthToken: () => null,
  fetchWithAuth: vi.fn(async () => ({ ok: true, json: async () => ({ preset_applied: true }) })),
}))

import router from '@/router'
import { useUserStore, type UserProfile } from '@/stores/useUserStore'
import { paletteNavItems } from '@/config/navItems'

const PROJECT = '/analytics/codebase/source-a'
const ADMIN_SCREENS = [
  '/analytics/codebase',
  PROJECT,
  `${PROJECT}/code-review`,
  `${PROJECT}/code-quality`,
  `${PROJECT}/code-generation`,
  `${PROJECT}/technical-debt`,
  `${PROJECT}/evolution`,
  '/analytics/conversation-flow',
  '/analytics/log-patterns',
  '/analytics/performance',
  '/analytics/precommit-hooks',
  '/analytics/bi',
  '/analytics/security',
  '/analytics/security/settings',
  '/analytics/audit',
  '/analytics/errors',
  '/experiments',
  '/llc/companies/company-a/automation/browser-automation',
]

function signIn(role: UserProfile['role']): void {
  const user = { id: 'u', username: 'u', displayName: 'U', role } as UserProfile
  useUserStore().login(user, { token: 't', expiresIn: 600 })
}

async function visit(path: string): Promise<string> {
  await router.push('/about').catch(() => undefined)
  await router.push(path).catch(() => undefined)
  return router.currentRoute.value.path
}

// Cold lazy-component imports of the real route table can exceed the 10s default.
describe('the screens that answer administrators only (#24383)', { timeout: 120_000 }, () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    setActivePinia(createPinia())
  })

  it.each(ADMIN_SCREENS)('%s sends an ordinary user home', async (path) => {
    signIn('user')
    expect(await visit(path)).toBe('/home')
  })

  it.each(['admin', 'superadmin'] as const)('a %s still opens every one of them', async (role) => {
    signIn(role)
    for (const path of ADMIN_SCREENS) expect(await visit(path)).toBe(path)
  })

  it('offers an ordinary user nothing that leads to one of them', async () => {
    signIn('user')
    const offered = paletteNavItems(false).map((item) => item.to)
    expect(offered.filter((to) => ADMIN_SCREENS.includes(to))).toEqual([])
    for (const to of new Set(offered)) {
      expect(ADMIN_SCREENS).not.toContain(await visit(to))
    }
  })

  it('offers Experiments in the administrators menu alone', () => {
    expect(paletteNavItems(false).map((item) => item.to)).not.toContain('/experiments')
    expect(paletteNavItems(true).map((item) => item.to)).toContain('/experiments')
  })

  it('/analytics leads an ordinary user to their usage, not back to the home page', async () => {
    signIn('user')
    expect(await visit('/analytics')).toBe('/analytics/usage')
  })

  it('/analytics leads an administrator to the codebase analytics', async () => {
    signIn('admin')
    expect(await visit('/analytics')).toBe('/analytics/codebase')
  })
})
