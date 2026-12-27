// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** Discovery keeps what the backend refused, and an answer without that field means none (#24007). */
import { describe, it, expect, vi, beforeEach } from 'vitest'

const { get } = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { get, post: vi.fn(), put: vi.fn() } }))

import { usePlugins } from '../usePlugins'

describe('usePlugins discoverPlugins', () => {
  beforeEach(() => vi.clearAllMocks())

  it('keeps the refused plugins', async () => {
    const refused = [{ name: 'child', reason: 'parent is missing' }]
    get.mockResolvedValue({ discovered: [], refused })
    const plugins = usePlugins()
    await plugins.discoverPlugins()
    expect(plugins.refused.value).toEqual(refused)
  })

  it('has none when the answer has no refused field', async () => {
    get.mockResolvedValue({ discovered: [] })
    const plugins = usePlugins()
    await plugins.discoverPlugins()
    expect(plugins.refused.value).toEqual([])
  })
})
