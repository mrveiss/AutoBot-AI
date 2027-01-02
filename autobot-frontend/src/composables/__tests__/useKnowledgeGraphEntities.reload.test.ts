// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #23560: a reload never throws away a "Load more" that is still running. */
import { describe, it, expect, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { useKnowledgeGraphEntities } from '@/composables/knowledge/useKnowledgeGraphEntities'

const api = vi.hoisted(() => ({ get: vi.fn(), call: vi.fn(), post: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: api }))
vi.mock('@/composables/knowledge/extractedGraphSource', () => ({
  EXTRACTED_ENTITY_LIMIT: 100,
  readExtractedGraph: async () => ({ entities: [], relations: [], relationsFailed: 0, more: false }),
}))

const fact = (id: string) => ({ id, name: id, type: 'fact', observations: [] })
const page = (ids: string[], cursor: string | null) => ({
  data: { entities: ids.map(fact), relations: [] },
  stats: { sections: [{ key: 'facts', cursor }] },
})

describe('reloadGraph beside Load more', () => {
  it('waits for the running page, then reads it again as part of what is shown', async () => {
    api.get.mockImplementation(async (url: string) =>
      url.includes('multi-source') ? page(['first'], '500:0') : { entities: [] },
    )
    let answer: (value: unknown) => void = () => undefined
    api.call.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)))
    api.call.mockResolvedValue(page(['second'], null))
    const graph = useKnowledgeGraphEntities()
    await graph.fetchGraphData()
    api.get.mockClear()

    const more = graph.loadMoreFacts()
    const reload = graph.reloadGraph()
    await flushPromises()
    expect(api.get).not.toHaveBeenCalled()
    answer(page(['second'], null))
    await Promise.all([more, reload])

    expect(graph.entities.value.map((entity) => entity.id)).toEqual(['first', 'second'])
    expect(api.call).toHaveBeenCalledTimes(2)
  })
})
