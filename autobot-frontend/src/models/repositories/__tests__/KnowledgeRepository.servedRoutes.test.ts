// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * #22613: getDocumentsByCategory and getSearchSuggestions call routes the backend serves.
 *
 * - category documents: GET /categories/path/{path} -> id, then GET /categories/{id}/facts
 * - search suggestions: POST /suggestions/context, titles are the suggestions
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { KnowledgeRepository } from '../KnowledgeRepository'
import { ENTRIES_MAX_PAGES } from '../knowledgeFactMapping'

vi.mock('@/config/ssot-config', async importOriginal => ({
  ...(await importOriginal<typeof import('@/config/ssot-config')>()),
  getApiBase: () => '/api',
  getBackendUrl: () => ''
}))

describe('KnowledgeRepository.getDocumentsByCategory (#22613)', () => {
  let repo: KnowledgeRepository
  let getSpy: ReturnType<typeof vi.fn>

  beforeEach(() => {
    repo = new KnowledgeRepository()
    getSpy = vi.fn()
    // @ts-expect-error - override inherited method for unit test isolation
    repo.get = getSpy
  })

  it('resolves the name through /categories/path then reads /categories/{id}/facts and maps the rows', async () => {
    getSpy
      .mockResolvedValueOnce({ data: { status: 'success', category: { id: 'cat-1', path: 'tech' } } })
      .mockResolvedValueOnce({
        data: {
          facts: [
            {
              id: 'f1',
              content: 'body',
              metadata: JSON.stringify({ title: 'T', source: 'S', tags: ['a'], category: 'tech' }),
              timestamp: '2026-01-02T03:04:05+00:00'
            }
          ],
          has_more: false
        }
      })

    const docs = await repo.getDocumentsByCategory('tech')

    expect(getSpy.mock.calls.map(c => c[0])).toEqual([
      '/api/knowledge_base/categories/path/tech',
      '/api/knowledge_base/categories/cat-1/facts?limit=500&offset=0'
    ])
    expect(docs).toHaveLength(1)
    expect(docs[0]).toMatchObject({ id: 'f1', title: 'T', content: 'body', source: 'S', tags: ['a'], category: 'tech' })
    expect(docs[0].createdAt.toISOString()).toBe('2026-01-02T03:04:05.000Z')
  })

  it('encodes each path segment but keeps the separators', async () => {
    getSpy.mockResolvedValueOnce({ data: { status: 'success', category: null } })
    await repo.getDocumentsByCategory('tech/c++ notes')
    expect(getSpy).toHaveBeenCalledWith('/api/knowledge_base/categories/path/tech/c%2B%2B%20notes')
  })

  it('returns no documents when the name resolves to no category', async () => {
    getSpy.mockResolvedValueOnce({ data: { status: 'success', category: null } })
    expect(await repo.getDocumentsByCategory('ghost')).toEqual([])
    expect(getSpy).toHaveBeenCalledTimes(1)
  })

  it('returns no documents when the path route answers 404', async () => {
    getSpy.mockRejectedValueOnce(new Error('HTTP 404: Not Found — Category not found'))
    expect(await repo.getDocumentsByCategory('ghost')).toEqual([])
    expect(getSpy).toHaveBeenCalledTimes(1)
  })

  it.each(['HTTP 500: Internal Server Error', 'HTTP 403: Forbidden', 'HTTP 400: Bad Request'])(
    'propagates a non-404 failure of the path route (%s)',
    async message => {
      getSpy.mockRejectedValueOnce(new Error(message))
      await expect(repo.getDocumentsByCategory('tech')).rejects.toThrow(message)
    }
  )

  it('stops at ENTRIES_MAX_PAGES while has_more stays true', async () => {
    getSpy.mockResolvedValueOnce({ data: { category: { id: 'c' } } })
    getSpy.mockResolvedValue({ data: { facts: [{ id: 'x' }], has_more: true } })

    const docs = await repo.getDocumentsByCategory('x')

    expect(getSpy).toHaveBeenCalledTimes(1 + ENTRIES_MAX_PAGES)
    expect(docs).toHaveLength(ENTRIES_MAX_PAGES)
  })

  it('follows has_more with the running offset', async () => {
    getSpy
      .mockResolvedValueOnce({ data: { category: { id: 'c' } } })
      .mockResolvedValueOnce({ data: { facts: [{ id: 'a' }, { id: 'b' }], has_more: true } })
      .mockResolvedValueOnce({ data: { facts: [{ id: 'c1' }], has_more: false } })

    const docs = await repo.getDocumentsByCategory('x')

    expect(docs.map(d => d.id)).toEqual(['a', 'b', 'c1'])
    expect(getSpy.mock.calls[2][0]).toBe('/api/knowledge_base/categories/c/facts?limit=500&offset=2')
  })
})

describe('KnowledgeRepository.getSearchSuggestions (#22613)', () => {
  let repo: KnowledgeRepository
  let postSpy: ReturnType<typeof vi.fn>

  beforeEach(() => {
    repo = new KnowledgeRepository()
    postSpy = vi.fn()
    // @ts-expect-error - override inherited method for unit test isolation
    repo.post = postSpy
  })

  it('POSTs the query as context to /suggestions/context and returns unique titles', async () => {
    postSpy.mockResolvedValue({
      data: { success: true, suggestions: [{ title: 'Redis pooling' }, { title: 'Redis pooling' }, { title: '' }, { fact_id: 'x' }] }
    })

    const out = await repo.getSearchSuggestions('  redis connection pooling ', 8)

    expect(postSpy).toHaveBeenCalledWith('/api/knowledge_base/suggestions/context', {
      context: 'redis connection pooling',
      limit: 8
    })
    expect(out).toEqual(['Redis pooling'])
  })

  it('clamps limit to the route maximum', async () => {
    postSpy.mockResolvedValue({ data: { suggestions: [] } })
    await repo.getSearchSuggestions('long enough query', 99)
    expect(postSpy.mock.calls[0][1]).toMatchObject({ limit: 20 })
  })

  it('does not call the route for a query shorter than the route minimum', async () => {
    expect(await repo.getSearchSuggestions('short')).toEqual([])
    expect(postSpy).not.toHaveBeenCalled()
  })

  it('returns an empty list when the request fails', async () => {
    postSpy.mockRejectedValue(new Error('boom'))
    expect(await repo.getSearchSuggestions('long enough query')).toEqual([])
  })
})
