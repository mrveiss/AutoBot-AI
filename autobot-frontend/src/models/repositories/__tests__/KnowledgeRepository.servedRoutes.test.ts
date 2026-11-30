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
import { HttpError } from '@autobot/ui'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// The default export is a Proxy over `{}` with only a `get` trap, so `vi.spyOn(apiClient, 'call')` throws
// "property call is not defined"; replace the module with a plain object (as ChatRepository.unassigned.test.ts does).
vi.mock('@/utils/ApiClient', () => ({ default: { call: vi.fn() } }))

import apiClient from '@/utils/ApiClient'

import { KnowledgeRepository } from '../KnowledgeRepository'
import { ENTRIES_MAX_PAGES } from '../knowledgeFactMapping'
import { FactMetadataDecodeError } from '../knowledgeServedRoutes'

const PATH_ROUTE = '/api/knowledge_base/categories/path/{path}'
const FACTS_ROUTE = '/api/knowledge_base/categories/{category_id}/facts'
const SUGGEST_ROUTE = '/api/knowledge_base/suggestions/context'

afterEach(() => {
  vi.restoreAllMocks()
})

describe('KnowledgeRepository.getDocumentsByCategory (#22613)', () => {
  let repo: KnowledgeRepository
  let callSpy: ReturnType<typeof vi.fn>

  beforeEach(() => {
    repo = new KnowledgeRepository()
    callSpy = vi.mocked(apiClient.call) as unknown as ReturnType<typeof vi.fn>
    callSpy.mockReset()
  })

  it('resolves the name through /categories/path then reads /categories/{id}/facts and maps the rows', async () => {
    callSpy
      .mockResolvedValueOnce({ status: 'success', category: { id: 'cat-1', path: 'tech' } })
      .mockResolvedValueOnce({
        facts: [
          {
            id: 'f1',
            content: 'body',
            metadata: JSON.stringify({ title: 'T', source: 'S', tags: ['a'], category: 'tech' }),
            timestamp: '2026-01-02T03:04:05+00:00'
          }
        ],
        has_more: false
      })

    const docs = await repo.getDocumentsByCategory('tech')

    expect(callSpy.mock.calls).toEqual([
      ['get', PATH_ROUTE, { path: { path: 'tech' } }],
      ['get', FACTS_ROUTE, { path: { category_id: 'cat-1' }, query: { limit: 500, offset: 0 } }]
    ])
    expect(docs).toHaveLength(1)
    expect(docs[0]).toMatchObject({ id: 'f1', title: 'T', content: 'body', source: 'S', tags: ['a'], category: 'tech' })
    expect(docs[0].createdAt.toISOString()).toBe('2026-01-02T03:04:05.000Z')
  })

  it('passes a nested category path whole as the path param (client encodes, route decodes)', async () => {
    callSpy.mockResolvedValueOnce({ status: 'success', category: null })
    await repo.getDocumentsByCategory('tech/c++ notes')
    expect(callSpy).toHaveBeenCalledWith('get', PATH_ROUTE, { path: { path: 'tech/c++ notes' } })
  })

  it('returns no documents when the name resolves to no category', async () => {
    callSpy.mockResolvedValueOnce({ status: 'success', category: null })
    expect(await repo.getDocumentsByCategory('ghost')).toEqual([])
    expect(callSpy).toHaveBeenCalledTimes(1)
  })

  it('returns no documents when the path route answers 404', async () => {
    callSpy.mockRejectedValueOnce(new HttpError(404, 'Category not found'))
    expect(await repo.getDocumentsByCategory('ghost')).toEqual([])
    expect(callSpy).toHaveBeenCalledTimes(1)
  })

  it.each([
    [500, 'Internal Server Error'],
    [403, 'Forbidden'],
    [400, 'Bad Request']
  ])('propagates a non-404 failure of the path route (%i)', async (status, message) => {
    callSpy.mockRejectedValueOnce(new HttpError(status, message))
    await expect(repo.getDocumentsByCategory('tech')).rejects.toThrow(`HTTP ${status}: ${message}`)
  })

  it('stops at ENTRIES_MAX_PAGES while has_more stays true', async () => {
    callSpy.mockResolvedValueOnce({ category: { id: 'c' } })
    callSpy.mockResolvedValue({ facts: [{ id: 'x' }], has_more: true })

    const docs = await repo.getDocumentsByCategory('x')

    expect(callSpy).toHaveBeenCalledTimes(1 + ENTRIES_MAX_PAGES)
    expect(docs).toHaveLength(ENTRIES_MAX_PAGES)
  })

  it('follows has_more with the running offset', async () => {
    callSpy
      .mockResolvedValueOnce({ category: { id: 'c' } })
      .mockResolvedValueOnce({ facts: [{ id: 'a' }, { id: 'b' }], has_more: true })
      .mockResolvedValueOnce({ facts: [{ id: 'c1' }], has_more: false })

    const docs = await repo.getDocumentsByCategory('x')

    expect(docs.map(d => d.id)).toEqual(['a', 'b', 'c1'])
    expect(callSpy.mock.calls[2]).toEqual([
      'get',
      FACTS_ROUTE,
      { path: { category_id: 'c' }, query: { limit: 500, offset: 500 } }
    ])
  })

  it('keeps paging past an empty filtered window while has_more is true, stepping by the page size', async () => {
    callSpy
      .mockResolvedValueOnce({ category: { id: 'c' } })
      .mockResolvedValueOnce({ facts: [{ id: 'a' }], has_more: true })
      .mockResolvedValueOnce({ facts: [], has_more: true })
      .mockResolvedValueOnce({ facts: [{ id: 'z' }], has_more: false })

    const docs = await repo.getDocumentsByCategory('x')

    expect(docs.map(d => d.id)).toEqual(['a', 'z'])
    expect(callSpy.mock.calls.slice(1).map(c => c[2].query.offset)).toEqual([0, 500, 1000])
  })

  it('throws a FactMetadataDecodeError naming the fact when its metadata is malformed', async () => {
    callSpy
      .mockResolvedValueOnce({ category: { id: 'c' } })
      .mockResolvedValueOnce({ facts: [{ id: 'ok' }, { id: 'bad', metadata: '{not json' }], has_more: false })

    const failure = repo.getDocumentsByCategory('x')
    await expect(failure).rejects.toBeInstanceOf(FactMetadataDecodeError)
    await expect(failure).rejects.toMatchObject({ factId: 'bad' })
  })

  it('maps a fact with absent metadata to defaults', async () => {
    callSpy
      .mockResolvedValueOnce({ category: { id: 'c' } })
      .mockResolvedValueOnce({ facts: [{ id: 'plain' }], has_more: false })
    expect((await repo.getDocumentsByCategory('x'))[0]).toMatchObject({ id: 'plain', tags: [] })
  })
})

describe('KnowledgeRepository.getSearchSuggestions (#22613)', () => {
  let repo: KnowledgeRepository
  let callSpy: ReturnType<typeof vi.fn>

  beforeEach(() => {
    repo = new KnowledgeRepository()
    callSpy = vi.mocked(apiClient.call) as unknown as ReturnType<typeof vi.fn>
    callSpy.mockReset()
  })

  it('POSTs the query as context to /suggestions/context and returns unique titles', async () => {
    callSpy.mockResolvedValue({
      success: true,
      suggestions: [{ title: 'Redis pooling' }, { title: 'Redis pooling' }, { title: '' }, { fact_id: 'x' }]
    })

    const out = await repo.getSearchSuggestions('  redis connection pooling ', 8)

    expect(callSpy).toHaveBeenCalledWith('post', SUGGEST_ROUTE, {
      body: { context: 'redis connection pooling', limit: 8 }
    })
    expect(out).toEqual(['Redis pooling'])
  })

  it('clamps limit to the route maximum', async () => {
    callSpy.mockResolvedValue({ suggestions: [] })
    await repo.getSearchSuggestions('long enough query', 99)
    expect(callSpy.mock.calls[0][2]).toMatchObject({ body: { limit: 20 } })
  })

  it('does not call the route for a query shorter than the route minimum', async () => {
    expect(await repo.getSearchSuggestions('short')).toEqual([])
    expect(callSpy).not.toHaveBeenCalled()
  })

  it('rejects when the request fails instead of returning an empty list', async () => {
    callSpy.mockRejectedValue(new Error('boom'))
    await expect(repo.getSearchSuggestions('long enough query')).rejects.toThrow('boom')
  })
})
