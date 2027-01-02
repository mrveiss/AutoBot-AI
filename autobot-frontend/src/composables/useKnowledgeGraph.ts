// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useKnowledgeGraph Composable (Issue #759)
 *
 * Provides reactive state and API methods for the Knowledge Graph Pipeline.
 * Handles entity search, relationship exploration, temporal events,
 * hierarchical summaries, and pipeline execution.
 */

import { ref, reactive } from 'vue'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { getApiBase } from '@/config/ssot-config'
import { useLoadingState } from '@/composables/useLoadingState'
import type { components } from '@/types/generated/api'

const logger = createLogger('useKnowledgeGraph')

// ============================================================================
// Types
// ============================================================================

export interface Entity {
  id: string
  name: string
  type: string
  description: string
  properties: Record<string, unknown>
  confidence: number
  source_document_ids: string[]
}

export interface Relationship {
  id: string
  source_entity: string
  source_type: string
  target_entity: string
  target_type: string
  relationship_type: string
  description: string
  confidence: number
  properties: Record<string, unknown>
}

export interface TemporalEvent {
  id: string
  name: string
  description: string
  event_type: string
  timestamp: string | null
  temporal_expression: string | null
  participants: string[]
  entity_name: string
  causal_links: string[]
}

export interface Summary {
  id: string
  content: string
  level: 'chunk' | 'section' | 'document'
  key_topics: string[]
  /** Set on search results only. */
  score: number
  document_id: string
  parent_id: string | null
  children_ids: string[]
}

export interface PipelineResult {
  pipeline_id: string
  status: string
  document_id: string
  stats: {
    chunks_processed: number
    entities_extracted: number
    relationships_created: number
    events_detected: number
    summaries_generated: number
  }
  duration_seconds: number
}

export interface DocumentOverview {
  document_id: string
  title: string
  document_summary: Summary | null
  section_summaries: Summary[]
  /** The overview route reports no counts. */
  entity_count?: number
  event_count?: number
  key_topics: string[]
}

export interface DrillDownResult {
  summary: Summary
  parent: Summary | null
  children: Summary[]
  breadcrumb: Array<{ id: string; level: string; label: string }>
  source_chunks: Array<{ id: string; content: string }>
}

export interface EntitySearchParams {
  query: string
  entity_types?: string[]
  limit?: number
}

export interface EventSearchParams {
  start_date?: string
  end_date?: string
  event_types?: string[]
  entity_name?: string
}

export interface SummarySearchParams {
  query: string
  level?: 'chunk' | 'section' | 'document' | ''
  top_k?: number
}

export interface PipelineConfig {
  document_id: string
  pipeline_name: string
  config?: Record<string, unknown>
}

// ============================================================================
// Wire shapes, and how the views' shapes are made from them
//
// The generated envelopes type each item as an open record (the summary overview and drill-down
// answers are `extra: allow`), so the item fields below follow the backend models:
// knowledge/pipeline/models/ and knowledge/summary_search.py.
// ============================================================================

type Schemas = components['schemas']

interface StoredEntity {
  id: string
  name: string
  entity_type: string
  description?: string
  properties?: Record<string, unknown>
  confidence?: number
  source_document_id?: string
}

interface StoredRelationship {
  id: string
  source_entity_id: string
  target_entity_id: string
  relationship_type: string
  description?: string
  confidence?: number
}

interface StoredEvent {
  id: string
  name: string
  description?: string
  event_type: string
  timestamp?: string | null
  temporal_expression?: string | null
  participants?: string[]
}

interface StoredSummary {
  id: string
  content: string
  score?: number
  metadata?: { level?: Summary['level']; document_id?: string; parent_summary_id?: string | null; key_topics?: string }
}

function toEntity(stored: StoredEntity): Entity {
  return {
    id: stored.id,
    name: stored.name,
    type: (stored.entity_type ?? '').toLowerCase(),
    description: stored.description ?? '',
    properties: stored.properties ?? {},
    confidence: stored.confidence ?? 0,
    source_document_ids: stored.source_document_id ? [stored.source_document_id] : [],
  }
}

/** A relationship names its ends by id: the name is that of a loaded entity, else the id. */
function toRelationship(stored: StoredRelationship, loaded: Entity[]): Relationship {
  const end = (id: string) => loaded.find((entity) => entity.id === id)
  return {
    id: stored.id,
    source_entity: end(stored.source_entity_id)?.name ?? stored.source_entity_id,
    source_type: end(stored.source_entity_id)?.type ?? '',
    target_entity: end(stored.target_entity_id)?.name ?? stored.target_entity_id,
    target_type: end(stored.target_entity_id)?.type ?? '',
    relationship_type: stored.relationship_type,
    description: stored.description ?? '',
    confidence: stored.confidence ?? 0,
    properties: {},
  }
}

/** No event route returns causal links, so there are none to show. */
function toEvent(stored: StoredEvent, loaded: Entity[]): TemporalEvent {
  const participants = (stored.participants ?? []).map((id) => loaded.find((entity) => entity.id === id)?.name ?? id)
  return {
    id: stored.id,
    name: stored.name,
    description: stored.description ?? '',
    event_type: stored.event_type,
    timestamp: stored.timestamp ?? null,
    temporal_expression: stored.temporal_expression || null,
    participants,
    entity_name: participants.join(', '),
    causal_links: [],
  }
}

function toSummary(stored: StoredSummary): Summary {
  const metadata = stored.metadata ?? {}
  return {
    id: stored.id,
    content: stored.content,
    level: metadata.level ?? 'chunk',
    key_topics: (metadata.key_topics ?? '').split(',').filter(Boolean),
    score: stored.score ?? 0,
    document_id: metadata.document_id ?? '',
    parent_id: metadata.parent_summary_id ?? null,
    children_ids: [],
  }
}

/** The view of an overview answer; null when it holds no summary. */
function toOverview(answer: Schemas['KnowledgeGraphDocumentOverviewResponse']): DocumentOverview | null {
  const whole = ((answer.document_summary as StoredSummary[] | null) ?? []).map(toSummary)
  const sections = ((answer.section_summaries as StoredSummary[] | undefined) ?? []).map(toSummary)
  if (whole.length === 0 && sections.length === 0) return null
  return {
    document_id: String(answer.document_id ?? ''),
    title: '',
    document_summary: whole[0] ?? null,
    section_summaries: sections,
    key_topics: [],
  }
}

/** The view of a drill-down answer; null when there is no summary to show. */
function toDrillDown(answer: Schemas['KnowledgeGraphDrillDownResponse']): DrillDownResult | null {
  if (!answer.summary) return null
  return {
    summary: toSummary(answer.summary as StoredSummary),
    parent: null,
    children: ((answer.children as StoredSummary[] | undefined) ?? []).map(toSummary),
    breadcrumb: [],
    source_chunks: [],
  }
}

/** The run route reports counts only; the duration is the time the request took. */
function toPipelineResult(answer: Schemas['PipelineRunResponse'], seconds: number): PipelineResult {
  return {
    pipeline_id: '',
    status: answer.errors?.length ? 'completed_with_errors' : 'completed',
    document_id: answer.document_id,
    stats: {
      chunks_processed: answer.chunks_count,
      entities_extracted: answer.entities_count,
      relationships_created: answer.relationships_count,
      events_detected: answer.events_count,
      summaries_generated: answer.summaries_count,
    },
    duration_seconds: seconds,
  }
}

// ============================================================================
// Shared singleton state (all composable consumers share one instance)
// ============================================================================

const entities = ref<Entity[]>([])
const relationships = ref<Relationship[]>([])
const events = ref<TemporalEvent[]>([])
const summaries = ref<Summary[]>([])
const { isLoading: loading, wrap } = useLoadingState()
const error = ref<string | null>(null)

const stats = reactive({
  entityCount: 0,
  eventCount: 0,
  summaryCount: 0,
})

const API_BASE = `${getApiBase()}/knowledge-graph`

// ============================================================================
// Composable
// ============================================================================

export function useKnowledgeGraph() {

  // --------------------------------------------------------------------
  // Helpers
  // --------------------------------------------------------------------

  function clearError(): void {
    error.value = null
  }

  function setError(err: unknown): void {
    error.value = err instanceof Error ? err.message : String(err)
    logger.error('Knowledge Graph error:', error.value)
  }

  function buildQueryString(params: Record<string, unknown>): string {
    const qs = new URLSearchParams()
    for (const [key, value] of Object.entries(params)) {
      if (value === undefined || value === null || value === '') continue
      if (Array.isArray(value)) {
        value.forEach(v => qs.append(key, String(v)))
      } else {
        qs.append(key, String(value))
      }
    }
    const result = qs.toString()
    return result ? `?${result}` : ''
  }

  // --------------------------------------------------------------------
  // Pipeline
  // --------------------------------------------------------------------

  async function runPipeline(
    config: PipelineConfig
  ): Promise<PipelineResult | null> {
    clearError()
    return wrap(async () => {
      try {
        const body: Schemas['PipelineRunRequest'] = { document_id: config.document_id, config: config.config }
        const started = Date.now()
        const data = await apiClient.post<Schemas['PipelineRunResponse']>(
          `${API_BASE}/pipeline/run`, body
        )
        logger.info('Pipeline completed:', data.document_id)
        return toPipelineResult(data, (Date.now() - started) / 1000)
      } catch (err) {
        setError(err)
        return null
      }
    })
  }

  // --------------------------------------------------------------------
  // Entities
  // --------------------------------------------------------------------

  /** The route filters by one stored (upper-case) type, so each picked type is its own read. */
  async function readEntities(params: EntitySearchParams): Promise<Entity[]> {
    const limit = params.limit ?? 50
    const types = params.entity_types?.length ? params.entity_types : [undefined]
    const answers = await Promise.all(
      types.map((type) => {
        const qs = buildQueryString({ query: params.query, entity_type: type?.toUpperCase(), limit })
        return apiClient.get<Schemas['KnowledgeGraphEntitiesResponse']>(`${API_BASE}/entities${qs}`)
      })
    )
    return answers.flatMap((answer) => (answer.entities as unknown as StoredEntity[]).map(toEntity)).slice(0, limit)
  }

  async function searchEntities(
    params: EntitySearchParams
  ): Promise<void> {
    clearError()
    await wrap(async () => {
      try {
        entities.value = await readEntities(params)
        stats.entityCount = entities.value.length
      } catch (err) {
        setError(err)
        entities.value = []
      }
    })
  }

  async function getRelationships(entityId: string): Promise<void> {
    clearError()
    await wrap(async () => {
      try {
        const data = await apiClient.get<Schemas['KnowledgeGraphEntityRelationshipsResponse']>(
          `${API_BASE}/entities/` +
          `${encodeURIComponent(entityId)}/relationships`
        )
        const stored = data.relationships as unknown as StoredRelationship[]
        relationships.value = stored.map((one) => toRelationship(one, entities.value))
      } catch (err) {
        setError(err)
        relationships.value = []
      }
    })
  }

  // --------------------------------------------------------------------
  // Temporal Events
  // --------------------------------------------------------------------

  async function readTimeline(entityName: string): Promise<TemporalEvent[]> {
    const data = await apiClient.get<Schemas['KnowledgeGraphEventTimelineResponse']>(
      `${API_BASE}/events/` +
      `${encodeURIComponent(entityName)}/timeline`
    )
    return (data.events as unknown as StoredEvent[]).map((one) => toEvent(one, entities.value))
  }

  /**
   * The search route takes the types as one comma-separated value and no entity: a named entity is
   * read from its timeline, and the other filters are applied to that.
   */
  async function readEvents(params: EventSearchParams): Promise<TemporalEvent[]> {
    const { start_date, end_date, event_types, entity_name } = params
    if (entity_name) {
      return (await readTimeline(entity_name)).filter((event) => {
        const day = (event.timestamp ?? '').slice(0, 10)
        if (start_date && day < start_date.slice(0, 10)) return false
        if (end_date && day > end_date.slice(0, 10)) return false
        return !event_types?.length || event_types.includes(event.event_type)
      })
    }
    const qs = buildQueryString({ start_date, end_date, event_types: event_types?.join(',') })
    const data = await apiClient.get<Schemas['KnowledgeGraphEventsResponse']>(`${API_BASE}/events${qs}`)
    return (data.events as unknown as StoredEvent[]).map((one) => toEvent(one, entities.value))
  }

  async function searchEvents(
    params: EventSearchParams
  ): Promise<void> {
    clearError()
    await wrap(async () => {
      try {
        events.value = await readEvents(params)
        stats.eventCount = events.value.length
      } catch (err) {
        setError(err)
        events.value = []
      }
    })
  }

  async function getTimeline(
    entityName: string
  ): Promise<TemporalEvent[]> {
    clearError()
    return wrap(async () => {
      try {
        return await readTimeline(entityName)
      } catch (err) {
        setError(err)
        return []
      }
    })
  }

  // --------------------------------------------------------------------
  // Summaries
  // --------------------------------------------------------------------

  async function searchSummaries(
    params: SummarySearchParams
  ): Promise<void> {
    clearError()
    await wrap(async () => {
      try {
        const qs = buildQueryString({
          query: params.query,
          level: params.level,
          top_k: params.top_k ?? 10,
        })
        const data = await apiClient.get<Schemas['KnowledgeGraphSummariesResponse']>(
          `${API_BASE}/summaries/search${qs}`
        )
        summaries.value = (data.summaries as unknown as StoredSummary[]).map(toSummary)
        stats.summaryCount = summaries.value.length
      } catch (err) {
        setError(err)
        summaries.value = []
      }
    })
  }

  async function getOverview(
    documentId: string
  ): Promise<DocumentOverview | null> {
    clearError()
    return wrap(async () => {
      try {
        const data = await apiClient.get<Schemas['KnowledgeGraphDocumentOverviewResponse']>(
          `${API_BASE}/documents/` +
          `${encodeURIComponent(documentId)}/overview`
        )
        return toOverview(data)
      } catch (err) {
        setError(err)
        return null
      }
    })
  }

  async function drillDown(
    summaryId: string
  ): Promise<DrillDownResult | null> {
    clearError()
    return wrap(async () => {
      try {
        const data = await apiClient.get<Schemas['KnowledgeGraphDrillDownResponse']>(
          `${API_BASE}/summaries/` +
          `${encodeURIComponent(summaryId)}/drill-down`
        )
        return toDrillDown(data)
      } catch (err) {
        setError(err)
        return null
      }
    })
  }

  return {
    // State
    entities,
    relationships,
    events,
    summaries,
    loading,
    error,
    stats,
    // Methods
    runPipeline,
    searchEntities,
    getRelationships,
    searchEvents,
    getTimeline,
    searchSummaries,
    getOverview,
    drillDown,
    clearError,
  }
}
