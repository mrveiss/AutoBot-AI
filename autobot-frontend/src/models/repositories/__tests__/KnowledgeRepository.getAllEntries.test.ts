// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** getAllEntries wires collectAllEntries to the entries endpoint (#22361, refs #22336). */
import { beforeEach, describe, expect, it, vi } from 'vitest'

import apiClient from '@/utils/ApiClient'
import { ENTRIES_PAGE_SIZE } from '../knowledgeFactMapping'
import { KnowledgeRepository } from '../KnowledgeRepository'

// Partial: KnowledgeRepository loads the typed ApiClient, which reads the real config at import (#21886).
vi.mock('@/config/ssot-config', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/config/ssot-config')>()),
  getApiBase: () => '/api',
  getBackendUrl: () => '',
}))
vi.mock('@/utils/ApiClient', () => ({ default: { call: vi.fn() } }))

const row = (id: string) => ({
  id,
  title: id,
  content: id,
  source: 's',
  category: 'c',
  type: 'document',
})

describe('KnowledgeRepository.getAllEntries', () => {
  beforeEach(() => {
    vi.mocked(apiClient.call).mockReset()
  })

  it('walks the cursor through the entries endpoint and reports total and truncated', async () => {
    vi.mocked(apiClient.call)
      .mockResolvedValueOnce({
        entries: [row('a'), row('b')],
        next_cursor: 'c1',
        count: 2,
        has_more: true,
      })
      .mockResolvedValueOnce({
        entries: [row('b'), row('c')],
        next_cursor: '',
        count: 2,
        has_more: false,
      })

    const result = await new KnowledgeRepository().getAllEntries()

    expect(vi.mocked(apiClient.call).mock.calls).toEqual([
      ['get', '/api/knowledge_base/entries', { query: { limit: ENTRIES_PAGE_SIZE, cursor: '0' } }],
      ['get', '/api/knowledge_base/entries', { query: { limit: ENTRIES_PAGE_SIZE, cursor: 'c1' } }],
    ])
    expect(result.success).toBe(true)
    expect(result.entries.map((e) => e.id)).toEqual(['a', 'b', 'c'])
    expect(result.total).toBe(3)
    expect(result.truncated).toBe(false)
  })
})
