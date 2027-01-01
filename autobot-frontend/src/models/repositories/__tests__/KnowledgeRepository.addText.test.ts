// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24012: the upload form asked who may read an entry, and the request left the answer out.
import { expect, it, vi } from 'vitest'

import { KnowledgeRepository } from '../KnowledgeRepository'

// Partial: KnowledgeRepository loads the typed ApiClient, which reads the real config at import (#21886).
vi.mock('@/config/ssot-config', async importOriginal => ({
  ...(await importOriginal<typeof import('@/config/ssot-config')>()),
  getApiBase: () => '/api',
  getBackendUrl: () => ''
}))

it('addTextToKnowledge sends the access level and the visibility', async () => {
  const repo = new KnowledgeRepository()
  const post = vi.fn().mockResolvedValue({ data: { success: true } })
  // @ts-expect-error - override inherited method for unit test isolation
  repo.post = post

  await repo.addTextToKnowledge({ content: 'C', title: 'T', category: 'K', tags: ['x'], access_level: 'general', visibility: 'system' })

  expect(post).toHaveBeenCalledWith('/api/knowledge_base/facts', {
    content: 'C',
    title: 'T',
    source: 'Manual Entry',
    category: 'K',
    tags: ['x'],
    access_level: 'general',
    visibility: 'system'
  })
})
