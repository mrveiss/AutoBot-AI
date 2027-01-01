// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * usePermissionStore reads the permission system and keeps approval memory. Mode and rules are read only (#23919),
 * and no request says who the caller is: the backend decides that (#24007).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const { fetchWithAuth, call } = vi.hoisted(() => ({ fetchWithAuth: vi.fn(), call: vi.fn() }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth }))
vi.mock('@/utils/ApiClient', () => ({ default: { call } }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getApiUrl: async (path: string) => path } }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api' }))

import { usePermissionStore } from '../usePermissionStore'

const reply = (body: unknown) => ({ ok: true, json: async () => body })
const rule = { tool: 'Bash', pattern: 'ls *', action: 'allow', description: '' }

describe('usePermissionStore', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setActivePinia(createPinia())
  })

  it('reads the mode and the rules on initialize, without is_admin', async () => {
    fetchWithAuth.mockImplementation(async (url: string) => {
      if (url.endsWith('/status')) return reply({ enabled: true, mode: 'default' })
      return reply({ allow: [rule], ask: [], deny: [] })
    })
    call.mockResolvedValue({ enabled: true, mode: 'plan', is_admin_only: false, allowed_modes: ['plan'] })
    const store = usePermissionStore()
    await store.initialize()
    expect(fetchWithAuth.mock.calls.map((call) => call[0])).toEqual([
      '/api/permissions/status',
      '/api/permissions/rules',
    ])
    expect(call.mock.calls).toEqual([['get', '/api/permissions/mode', { signal: expect.any(AbortSignal) }]])
    expect(store.currentMode).toBe('plan')
    expect(store.allowRules).toEqual([rule])
  })

  it('checks a command', async () => {
    call.mockResolvedValue({ result: 'ask' })
    await expect(usePermissionStore().checkCommand('ls')).resolves.toEqual({ result: 'ask' })
    expect(call.mock.calls).toEqual([['post', '/api/permissions/check', { body: { command: 'ls', tool: 'Bash' } }]])
  })

  it('reports a failed read of the mode, and says nothing about a cancelled one', async () => {
    const store = usePermissionStore()
    call.mockRejectedValueOnce(new Error('HTTP 500'))
    await store.fetchMode()
    expect(store.error).toBe('HTTP 500')
    call.mockRejectedValueOnce(new DOMException('gone', 'AbortError'))
    await store.fetchMode()
    expect(store.error).toBeNull()
  })

  it('reads the approval memory of a project', async () => {
    fetchWithAuth.mockResolvedValue(reply({ project_path: '/p', approvals: [] }))
    await expect(usePermissionStore().fetchProjectApprovals('/p', 'u1')).resolves.toEqual([])
    expect(fetchWithAuth.mock.calls[0][0]).toBe('/api/permissions/memory/%2Fp?user_id=u1')
  })

  it('offers no way to change the mode or the rules', () => {
    const store = usePermissionStore()
    for (const action of ['setMode', 'addRule', 'removeRule']) expect(store).not.toHaveProperty(action)
  })
})
