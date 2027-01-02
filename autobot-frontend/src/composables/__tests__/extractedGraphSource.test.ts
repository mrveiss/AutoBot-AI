// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #17612: the extracted store is read into the graph's neutral node and link shape, bounded. */
import { describe, it, expect, beforeEach, vi } from 'vitest'

vi.mock('@/utils/ApiClient', () => ({ default: { call: vi.fn(), get: vi.fn(), post: vi.fn() } }))
vi.mock('@/config/ssot-config', () => ({ getApiBase: () => '/api' }))

import apiClient from '@/utils/ApiClient'
import { useKnowledgeGraph } from '../useKnowledgeGraph'
import {
  EXTRACTED_ENTITY_LIMIT,
  readDocumentSummaries,
  readExtractedGraph,
} from '../knowledge/extractedGraphSource'

const ENTITIES = '/api/knowledge-graph/entities'
const stored = (id: string) => ({
  id,
  name: id,
  entity_type: 'CONCEPT',
  description: 'about it',
  source_document_id: 'doc-1',
})
const link = { source_entity_id: 'e1', target_entity_id: 'e2', relationship_type: 'USES' }

const answer = (entities: unknown, relationships: () => unknown = () => ({ relationships: [] })) =>
  vi.mocked(apiClient.call).mockImplementation((async (_method: string, path: string) =>
    path === ENTITIES ? entities : relationships()) as never)

beforeEach(() => {
  vi.mocked(apiClient.call).mockReset()
})

describe('readExtractedGraph', () => {
  it('maps an entity and a relationship to a node and a link', async () => {
    answer({ entities: [stored('e1')] }, () => ({ relationships: [link] }))

    const graph = await readExtractedGraph()

    expect(graph.entities).toEqual([
      {
        id: 'e1',
        name: 'e1',
        type: 'concept',
        observations: ['about it'],
        metadata: { extracted: true, documentId: 'doc-1' },
      },
    ])
    expect(graph.relations).toEqual([{ from: 'e1', to: 'e2', type: 'uses' }])
    expect(graph.more).toBe(false)
  })

  it('asks for one more than it returns, and says that more exist', async () => {
    answer({ entities: Array.from({ length: EXTRACTED_ENTITY_LIMIT + 1 }, (_, i) => stored(`e${i}`)) })

    const graph = await readExtractedGraph()

    expect(apiClient.call).toHaveBeenCalledWith('get', ENTITIES, { query: { limit: EXTRACTED_ENTITY_LIMIT + 1 } })
    expect(graph.entities).toHaveLength(EXTRACTED_ENTITY_LIMIT)
    expect(graph.more).toBe(true)
  })

  it('counts the entities whose relationships could not be read', async () => {
    answer({ entities: [stored('e1'), stored('e2')] }, () => {
      throw new Error('down')
    })

    await expect(readExtractedGraph()).resolves.toMatchObject({ relationsFailed: 2, relations: [] })
  })

  it('rejects an answer without a list rather than reading it as empty', async () => {
    answer({})

    await expect(readExtractedGraph()).rejects.toThrow()
  })
})

describe('readDocumentSummaries', () => {
  it('lists the document summary before the section summaries', async () => {
    vi.mocked(apiClient.call).mockResolvedValue({
      document_summary: [{ id: 'd', content: 'whole' }],
      section_summaries: [{ id: 's', content: 'part' }],
    } as never)

    await expect(readDocumentSummaries('doc-1')).resolves.toEqual([
      { id: 'd', content: 'whole' },
      { id: 's', content: 'part' },
    ])
  })
})

describe('useKnowledgeGraph reads the shapes the routes answer with (#17612)', () => {
  const routes = (answers: Record<string, unknown>) =>
    vi.mocked(apiClient.get).mockImplementation((async (url: string) =>
      Object.entries(answers).find(([part]) => url.includes(part))?.[1]) as never)
  const entity = { ...stored('e1'), entity_type: 'PERSON', confidence: 0.5, properties: {} }
  const summary = { id: 's1', content: 'whole', metadata: { level: 'section', document_id: 'doc-1', key_topics: 'a,b' } }

  beforeEach(() => {
    vi.mocked(apiClient.get).mockReset()
  })

  it('shows an entity and names the ends of its relationships', async () => {
    const other = { ...entity, id: 'e2', name: 'Riga' }
    routes({
      '/relationships': { relationships: [{ ...link, id: 'r1' }] },
      '/entities?': { entities: [entity, other] },
    })
    const graph = useKnowledgeGraph()

    await graph.searchEntities({ query: 'e' })
    await graph.getRelationships('e1')

    expect(graph.entities.value[0]).toMatchObject({ type: 'person', source_document_ids: ['doc-1'] })
    expect(graph.relationships.value[0]).toMatchObject({ source_entity: 'e1', target_entity: 'Riga' })
  })

  it('asks for each picked type in the stored spelling', async () => {
    routes({ '/entities?': { entities: [] } })

    await useKnowledgeGraph().searchEntities({ query: 'e', entity_types: ['person', 'concept'] })

    const asked = vi.mocked(apiClient.get).mock.calls.map(([url]) => String(url))
    expect(asked[0]).toContain('entity_type=PERSON')
    expect(asked[1]).toContain('entity_type=CONCEPT')
  })

  it('reads an event without causal links, and the types as one value', async () => {
    const event = { id: 'v1', name: 'Met', event_type: 'action', participants: ['e9'], temporal_expression: '' }
    routes({ '/events?': { events: [event] } })
    const graph = useKnowledgeGraph()

    await graph.searchEvents({ event_types: ['action', 'change'] })

    expect(String(vi.mocked(apiClient.get).mock.calls[0][0])).toContain('event_types=action%2Cchange')
    expect(graph.events.value[0]).toMatchObject({ participants: ['e9'], causal_links: [], temporal_expression: null })
  })

  it('reads summaries, the overview and a drill-down from their stored form', async () => {
    routes({
      '/summaries/search': { summaries: [{ ...summary, score: 0.9 }] },
      '/overview': { document_id: 'doc-1', document_summary: [summary], section_summaries: [] },
      '/drill-down': { summary, children: [{ ...summary, id: 's2' }], level: 'section' },
    })
    const graph = useKnowledgeGraph()

    await graph.searchSummaries({ query: 'w' })

    expect(graph.summaries.value[0]).toMatchObject({ level: 'section', key_topics: ['a', 'b'], document_id: 'doc-1' })
    await expect(graph.getOverview('doc-1')).resolves.toMatchObject({ document_summary: { id: 's1' } })
    await expect(graph.drillDown('s1')).resolves.toMatchObject({ children: [{ id: 's2' }], source_chunks: [] })
  })

  it('reads a missing summary as nothing to show', async () => {
    routes({
      '/overview': { document_id: 'doc-1', document_summary: [], section_summaries: [] },
      '/drill-down': { summary: null, children: [] },
    })
    const graph = useKnowledgeGraph()

    await expect(graph.getOverview('doc-1')).resolves.toBeNull()
    await expect(graph.drillDown('s1')).resolves.toBeNull()
  })

  it('reads the run counts the pipeline answers with', async () => {
    vi.mocked(apiClient.post).mockResolvedValue({ document_id: 'doc-1', entities_count: 3, errors: [] } as never)

    const result = await useKnowledgeGraph().runPipeline({ document_id: 'doc-1', pipeline_name: 'default' })

    expect(result).toMatchObject({ status: 'completed', stats: { entities_extracted: 3 } })
    expect(result?.duration_seconds).toBeGreaterThanOrEqual(0)
  })
})
