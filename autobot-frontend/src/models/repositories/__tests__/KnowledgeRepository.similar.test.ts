// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * #18751: getSimilarDocuments calls the served route GET /api/knowledge_base/documents/{id}/similar
 * and maps its search-result shaped reply ({ success, results }) to SearchResults.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { KnowledgeRepository } from '../KnowledgeRepository'

// Partial: KnowledgeRepository loads the typed ApiClient, which reads the real config at import (#21886).
vi.mock('@/config/ssot-config', async importOriginal => ({
  ...(await importOriginal<typeof import('@/config/ssot-config')>()),
  getApiBase: () => '/api',
  getBackendUrl: () => ''
}))

describe('KnowledgeRepository.getSimilarDocuments (#18751)', () => {
  let repo: KnowledgeRepository
  let getSpy: ReturnType<typeof vi.fn>

  beforeEach(() => {
    repo = new KnowledgeRepository()
    getSpy = vi.fn()
    // @ts-expect-error - override inherited method for unit test isolation
    repo.get = getSpy
  })

  it('GETs the served by-id route with the limit and maps the results', async () => {
    getSpy.mockResolvedValue({
      data: {
        success: true,
        results: [{ content: 'body', node_id: 'n1', score: 0.8, metadata: { fact_id: 'f1', title: 'Beta' } }]
      }
    })

    const docs = await repo.getSimilarDocuments('doc-1', 3)

    expect(getSpy).toHaveBeenCalledWith('/api/knowledge_base/documents/doc-1/similar?limit=3')
    expect(docs).toHaveLength(1)
    expect(docs[0].score).toBe(0.8)
    expect(docs[0].document.id).toBe('f1')
    expect(docs[0].document.title).toBe('Beta')
  })

  it('maps an empty answer to an empty list', async () => {
    getSpy.mockResolvedValue({ data: { success: true, results: [] } })
    expect(await repo.getSimilarDocuments('doc-1')).toEqual([])
  })
})
