// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What the extraction pipeline stored, read for the knowledge graph (#17612): entities, their
 * relationships, and the summaries of the fact an entity came from. Every route answers only what the
 * caller may read. Each read rejects when it cannot be made, so "nothing stored" stays a true statement.
 */

import apiClient from '@/utils/ApiClient'
import type { GraphEntity, GraphRelation } from '@/composables/knowledge/useKnowledgeGraphEntities'

/** The most extracted entities one graph draws; one more is asked for, to know that more exist. */
export const EXTRACTED_ENTITY_LIMIT = 100
const RELATION_READS_AT_ONCE = 10

interface StoredEntity {
  id: string
  name: string
  canonical_name?: string
  entity_type?: string
  description?: string
  source_document_id?: string
}

interface StoredRelationship {
  source_entity_id: string
  target_entity_id: string
  relationship_type: string
}

export interface StoredSummary {
  id: string
  content: string
  metadata?: { level?: string }
}

export interface SummaryBranch {
  summary: StoredSummary | null
  children: StoredSummary[]
}

export interface ExtractedGraph {
  entities: GraphEntity[]
  relations: GraphRelation[]
  /** Entities whose relationships could not be read. */
  relationsFailed: number
  /** True when the store holds more readable entities than are returned here. */
  more: boolean
}

/** The list under *key*; an answer without it is a read that failed, not an empty store. */
function _listOf<T>(response: unknown, key: string): T[] {
  const list = (response as Record<string, unknown> | undefined)?.[key]
  if (!Array.isArray(list)) throw new Error('')
  return list as T[]
}

function _toEntity(stored: StoredEntity): GraphEntity {
  return {
    id: stored.id,
    name: stored.canonical_name || stored.name,
    type: (stored.entity_type ?? '').toLowerCase(),
    observations: stored.description ? [stored.description] : [],
    metadata: { extracted: true, documentId: stored.source_document_id },
  }
}

export async function readRelationships(entityId: string): Promise<GraphRelation[]> {
  const response: unknown = await apiClient.call('get', '/api/knowledge-graph/entities/{entity_id}/relationships', {
    path: { entity_id: entityId },
  })
  return _listOf<StoredRelationship>(response, 'relationships').map((stored) => ({
    from: stored.source_entity_id,
    to: stored.target_entity_id,
    type: stored.relationship_type.toLowerCase(),
  }))
}

export async function readExtractedGraph(): Promise<ExtractedGraph> {
  const response: unknown = await apiClient.call('get', '/api/knowledge-graph/entities', {
    query: { limit: EXTRACTED_ENTITY_LIMIT + 1 },
  })
  const listed = _listOf<StoredEntity>(response, 'entities')
  const entities = listed.slice(0, EXTRACTED_ENTITY_LIMIT).map(_toEntity)
  const relations: GraphRelation[] = []
  let relationsFailed = 0
  for (let start = 0; start < entities.length; start += RELATION_READS_AT_ONCE) {
    const batch = entities.slice(start, start + RELATION_READS_AT_ONCE)
    for (const read of await Promise.allSettled(batch.map((entity) => readRelationships(entity.id)))) {
      if (read.status === 'fulfilled') relations.push(...read.value)
      else relationsFailed += 1
    }
  }
  return { entities, relations, relationsFailed, more: listed.length > EXTRACTED_ENTITY_LIMIT }
}

/** The document summary and section summaries of the fact *documentId*. */
export async function readDocumentSummaries(documentId: string): Promise<StoredSummary[]> {
  const response: unknown = await apiClient.call('get', '/api/knowledge-graph/documents/{document_id}/overview', {
    path: { document_id: documentId },
  })
  const overview = response as { document_summary?: StoredSummary[] | null } | undefined
  return [...(overview?.document_summary ?? []), ..._listOf<StoredSummary>(response, 'section_summaries')]
}

export async function readSummaryBranch(summaryId: string): Promise<SummaryBranch> {
  const response: unknown = await apiClient.call('get', '/api/knowledge-graph/summaries/{summary_id}/drill-down', {
    path: { summary_id: summaryId },
  })
  const children = _listOf<StoredSummary>(response, 'children')
  return { summary: (response as SummaryBranch).summary ?? null, children }
}
