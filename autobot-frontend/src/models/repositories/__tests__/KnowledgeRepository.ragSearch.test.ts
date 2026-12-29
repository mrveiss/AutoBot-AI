// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #24174: the enhanced and the plain search turn a backend hit into the same SearchResult. */
import { describe, expect, it, vi } from 'vitest'

import { KnowledgeRepository } from '../KnowledgeRepository'

// Partial: KnowledgeRepository loads the typed ApiClient, which reads the real config at import (#21886).
vi.mock('@/config/ssot-config', async importOriginal => ({
  ...(await importOriginal<typeof import('@/config/ssot-config')>()),
  getApiBase: () => '/api',
  getBackendUrl: () => ''
}))

const metadata = { fact_id: 'f1', title: 'Beta', category: 'docs', type: 'note', access_level: 'general' }
const data = {
  status: 'success',
  synthesized_response: 'answer',
  query: 'q',
  results: [{ content: 'body', node_id: 'n1', score: 0.8, metadata }]
}

const repository = () => {
  const repo = new KnowledgeRepository()
  // @ts-expect-error - override inherited method for unit test isolation
  repo.post = vi.fn().mockResolvedValue({ data })
  return repo
}

describe('KnowledgeRepository search shapes (#24174)', () => {
  it('maps enhanced hits as plain ones, with category and access level', async () => {
    const enhanced = await repository().ragSearch({ query: 'q' })
    const plain = await repository().searchKnowledge({ query: 'q' })

    expect(enhanced.synthesized_response).toBe('answer')
    for (const [hit] of [enhanced.results, plain]) {
      expect(hit.document).toMatchObject({ id: 'f1', title: 'Beta', content: 'body', category: 'docs' })
      expect(hit.document.metadata).toMatchObject({ access_level: 'general' })
      expect(hit.score).toBe(0.8)
    }
  })
})
