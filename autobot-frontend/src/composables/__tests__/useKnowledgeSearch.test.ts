// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Unit tests for useKnowledgeSearch (extracted from KnowledgeSearch.vue)
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ref } from 'vue'

const ragSearch = vi.fn()
const searchKnowledge = vi.fn()
vi.mock('@/models/repositories', () => ({
  knowledgeRepository: { ragSearch: (...a: unknown[]) => ragSearch(...a), searchKnowledge: (...a: unknown[]) => searchKnowledge(...a) },
}))

import { useKnowledgeSearch } from '../knowledge/useKnowledgeSearch'

describe('useKnowledgeSearch', () => {
  beforeEach(() => { ragSearch.mockReset(); searchKnowledge.mockReset() })

  it('traditional search passes the injected category as a filter', async () => {
    searchKnowledge.mockResolvedValue([{ document: { id: '1' } }])
    const category = ref<string | null>('linux')
    const s = useKnowledgeSearch(category)
    s.searchQuery.value = 'grep'
    await s.handleSearch()
    expect(searchKnowledge).toHaveBeenCalledWith(expect.objectContaining({
      query: 'grep', use_rag: false, filters: { categories: ['linux'] },
    }))
    expect(s.searchResults.value).toHaveLength(1)
    expect(s.searchPerformed.value).toBe(true)
    expect(s.lastSearchQuery.value).toBe('grep')
  })

  it('RAG search failure falls back to traditional search and records ragError', async () => {
    ragSearch.mockRejectedValue(new Error('rag down'))
    searchKnowledge.mockResolvedValue([])
    const s = useKnowledgeSearch(ref(null))
    s.useRagSearch.value = true
    s.searchQuery.value = 'x'
    await s.handleSearch()
    expect(s.ragError.value).toBe('rag down')
    expect(searchKnowledge).toHaveBeenCalled()
  })

  it('access-level filter is applied client-side', async () => {
    searchKnowledge.mockResolvedValue([
      { document: { id: '1', access_level: 'system' } },
      { document: { id: '2', access_level: 'user' } },
    ])
    const s = useKnowledgeSearch(ref(null))
    s.selectedAccessLevel.value = 'system'
    s.searchQuery.value = 'x'
    await s.handleSearch()
    expect(s.searchResults.value.map(r => r.document?.id)).toEqual(['1'])
  })

  it('enhanced results survive the category and access-level filters (#24174)', async () => {
    const hit = (id: string, category: string) =>
      ({ document: { id, category, metadata: { access_level: 'general' } } })
    ragSearch.mockResolvedValue({ results: [hit('1', 'docs'), hit('2', 'other')] })
    const s = useKnowledgeSearch(ref('docs'))
    s.useRagSearch.value = true
    s.selectedAccessLevel.value = 'general'
    s.searchQuery.value = 'x'
    await s.handleSearch()
    expect(s.searchResults.value.map(r => r.document?.id)).toEqual(['1'])
  })

  it('a search that completes after clearResults does not bring the results pane back', async () => {
    let release!: (r: unknown) => void
    searchKnowledge.mockReturnValueOnce(new Promise((resolve) => { release = resolve }))
    const s = useKnowledgeSearch(ref(null))
    s.searchQuery.value = 'x'
    const pending = s.handleSearch()
    s.clearResults()
    release([{ document: { id: '1' } }])
    await pending
    expect(s.searchPerformed.value).toBe(false)
    expect(s.isSearching.value).toBe(false)
  })

  it('a late completion after clearResults writes no results, response or error', async () => {
    let release!: (r: unknown) => void
    let fail!: (e: Error) => void
    ragSearch.mockReturnValueOnce(new Promise((resolve) => { release = resolve }))
    const s = useKnowledgeSearch(ref(null))
    s.useRagSearch.value = true
    s.searchQuery.value = 'x'
    const ok = s.handleSearch()
    s.clearResults()
    release({ results: [{ document: { id: '1' } }] })
    await ok
    expect([s.searchResults.value, s.ragResponse.value, s.ragError.value]).toEqual([[], null, null])
    ragSearch.mockReturnValueOnce(new Promise((_, reject) => { fail = reject }))
    searchKnowledge.mockResolvedValue([{ document: { id: 'late' } }])
    const bad = s.handleSearch()
    s.clearResults()
    fail(new Error('late'))
    await bad
    expect([s.searchResults.value, s.ragError.value]).toEqual([[], null])
    expect(searchKnowledge).not.toHaveBeenCalled()
  })

  it('a slow search A finishing after a newer search B leaves the results of B', async () => {
    let releaseA!: (r: unknown) => void
    searchKnowledge
      .mockReturnValueOnce(new Promise((resolve) => { releaseA = resolve }))
      .mockResolvedValueOnce([{ document: { id: 'B' } }])
    const s = useKnowledgeSearch(ref(null))
    s.searchQuery.value = 'a'
    const a = s.handleSearch()
    s.searchQuery.value = 'b'
    await s.handleSearch()
    releaseA([{ document: { id: 'A' } }])
    await a
    expect(s.searchResults.value).toEqual([{ document: { id: 'B' } }])
    expect(s.lastSearchQuery.value).toBe('b')
  })

  it('clearResults resets search state', async () => {
    searchKnowledge.mockResolvedValue([{ document: { id: '1' } }])
    const s = useKnowledgeSearch(ref(null))
    s.searchQuery.value = 'x'
    await s.handleSearch()
    s.clearResults()
    expect(s.searchResults.value).toEqual([])
    expect(s.searchPerformed.value).toBe(false)
    expect(s.ragResponse.value).toBeNull()
  })
})
