// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useKnowledgeGraphEntities
 *
 * Encapsulates all HTTP fetching for the KnowledgeGraph component (#6040):
 *   - fetchGraphData()  — parallel read of unified graph, memory entities and extracted entities (#17612)
 *   - fetchMemoryRelations() — parallel per-entity GET for relations
 *   - createGraphEntity()   — POST to create a new memory entity
 *
 * All calls use apiClient (Pattern B) inside useLoadingState.wrap() so
 * authentication, retries, and error serialisation are handled centrally.
 */

import { computed, ref, readonly, type Ref } from 'vue'
import apiClient from '@/utils/ApiClient'
import { getApiBase } from '@/config/ssot-config'
import { useLoadingState } from '@/composables/useLoadingState'
import { createLogger } from '@/utils/debugUtils'
import i18n from '@/i18n'
import { readExtractedGraph } from '@/composables/knowledge/extractedGraphSource'

const logger = createLogger('useKnowledgeGraphEntities')

// ============================================================================
// Types
// ============================================================================

/**
 * What the last load got from one of the stores the graph is assembled from.
 *
 * #17612: without this, `entities.length === 0` was the only thing the view
 * could ask, and it cannot tell "both stores were read and hold nothing" from
 * "a store could not be read". Those need opposite words on screen -- one
 * invites you to create an entity, the other is a failure to report -- and the
 * old code showed the invitation for both.
 */
export interface GraphSourceOutcome {
  /** Stable key naming the store; the view maps it to a translated label. */
  key: 'unified' | 'memory' | 'extracted'
  /** True when this store was read. A read that returned nothing is still ok. */
  ok: boolean
  /** Entities this store contributed. Meaningful only when `ok`. */
  count: number
  /** Why the read failed, or '' when it did not. */
  error: string
}

export interface GraphEntity {
  id: string
  name: string
  type: string
  created_at?: number
  updated_at?: number
  observations: string[]
  metadata?: Record<string, unknown>
}

export interface GraphRelation {
  from: string
  to: string
  type: string
  strength?: number
}

export interface NewEntityPayload {
  name: string
  type: string
  observations: string
}

export interface GraphData {
  entities: GraphEntity[]
  relations: GraphRelation[]
}

// ============================================================================
// Composable
// ============================================================================

export interface UseKnowledgeGraphEntitiesReturn {
  /** Current entity list (merged from unified KB + memory endpoints). */
  entities: Readonly<Ref<GraphEntity[]>>
  /** Current relation list (deduplicated). */
  relations: Readonly<Ref<GraphRelation[]>>
  /** True while a load or create operation is in-flight. */
  isLoading: Readonly<Ref<boolean>>
  /** True while the next facts page is loading; the drawn graph stays mounted (unlike `isLoading`). */
  isLoadingMore: Readonly<Ref<boolean>>
  /** Last error message, or empty string. */
  errorMessage: Ref<string>
  /**
   * Per-store outcome of the last load, empty before the first one.
   *
   * This is the state a view needs to say something true about an empty
   * graph; `entities.length` alone cannot (#17612).
   */
  sources: Readonly<Ref<GraphSourceOutcome[]>>
  /**
   * Fetch all graph data and update `entities`/`relations`/`sources`.
   *
   * Does not reject. A store that cannot be read is reported in `sources`,
   * not thrown: the old rejection also aborted the caller's Cytoscape
   * initialisation and arrived unhandled from `onMounted` (#17612).
   */
  fetchGraphData: () => Promise<void>
  /**
   * Read the shown graph again without the spinner, as many facts pages as are shown (#23560). A fact
   * named in *namedFacts*, or shown now, that the pages no longer hold is read by its id, so the
   * listing's order never adds or drops a node; one that may not be read is not returned.
   *
   * Does not reject. When a store, page or relation that was read before cannot be read now, what is
   * shown is kept: unreadable data is not deleted data. Waits for a running next page.
   *
   * A shown link between two facts that are still shown stays although the answer lacks it (the route looks
   * links up for only some facts), unless *linkChanges* names it as removed.
   */
  reloadGraph: (namedFacts?: readonly string[], linkChanges?: readonly LinkChange[]) => Promise<void>
  /**
   * Create a new memory entity, push it into `entities`, and return the
   * created entity (or null if the response shape is unexpected).
   */
  createGraphEntity: (payload: NewEntityPayload) => Promise<GraphEntity | null>
  /** True when more extracted entities exist than the graph draws (#17612). */
  hasMoreExtracted: Readonly<Ref<boolean>>
  /** True while the facts scan has a cursor to continue from (more readable facts may exist). */
  hasMoreFacts: Readonly<Ref<boolean>>
  /**
   * Read the next page of facts from the server's scan cursor and merge it into
   * `entities`/`relations`. Does not reject; a failure is reported in `errorMessage`. Calls are
   * serialised: one made while another is in flight joins it instead of re-reading the same cursor.
   */
  loadMoreFacts: () => Promise<void>
}

/** The relations with repeats of one `(from, to, type)` edge dropped, first occurrence kept (#20945). */
function _dedupeRelations(all: GraphRelation[]): GraphRelation[] {
  const seen = new Set<string>()
  return all.filter((r) => {
    const key = JSON.stringify([r.from, r.to, r.type]) // `-`-joined ids collide: a-b|c vs a|b-c
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

/** What an event says of a relation, by its `from|type|to` name; a type of `*` names every type. */
export interface LinkChange {
  id: string
  removed: boolean
}

function _names(id: string, link: GraphRelation): boolean {
  const [from, type, to] = id.split('|')
  return link.from === from && link.to === to && (type === '*' || type === link.type)
}

/** The most facts one request names; the server accepts this many. */
const NAMED_FACTS_PER_REQUEST = 200
/** The rest of a request by id. All but `include_buckets` are the server's own defaults, which the contract asks for. */
const NAMED_FACTS_REQUEST = {
  max_facts: 50, offset: 0, include_buckets: false, max_depth: 2, include_categories: true, include_relations: true,
}

/** One read of the two stores, not yet shown. */
interface GraphSnapshot {
  sources: GraphSourceOutcome[]
  entities: GraphEntity[]
  relations: GraphRelation[]
  cursor: string | null
  factsFailed: boolean
  relationsFailed: number
  moreExtracted: boolean
}

/** Whether the facts section of a response reports its source as unreadable (the server's `failed` flag). */
function _factsFailedOf(payload: unknown): boolean {
  const stats = (payload as { stats?: { sections?: Array<{ key: string; failed?: boolean }> } } | undefined)?.stats
  return stats?.sections?.find((section) => section.key === 'facts')?.failed === true
}

export function useKnowledgeGraphEntities(): UseKnowledgeGraphEntitiesReturn {
  const entities = ref<GraphEntity[]>([])
  const relations = ref<GraphRelation[]>([])
  const errorMessage = ref('')
  const sources = ref<GraphSourceOutcome[]>([])
  /** The facts section's `cursor` of the last response (#20945); null once the listing is exhausted. */
  const factsCursor = ref<string | null>(null)
  const moreExtracted = ref(false)
  const { isLoading, wrap } = useLoadingState()
  // A separate flag: `isLoading` swaps the drawn graph for a spinner, which a next page must not do (#20945).
  const isLoadingMore = ref(false)
  // The shared next-page read belongs to the epoch it started in: a refresh bumps `loadEpoch`, which orphans it.
  let moreInFlight: { epoch: number; promise: Promise<void> } | null = null
  let loadEpoch = 0 // a refresh bumps it, so a next page read for the old cursor is dropped
  let morePages = 0 // next pages merged into the shown graph, which a reload has to read again
  let fullLoad: Promise<void> = Promise.resolve()
  const unshown = new Set<string>() // facts events named, kept until a reload has looked for them
  const cut = new Set<string>() // links events named as removed, kept until a reload has dropped them

  // --------------------------------------------------------------------------
  // Internal helpers
  // --------------------------------------------------------------------------

  /**
   * Fetch per-entity relations for a set of memory entities using parallel
   * requests. Deduplicates the merged result before storing.
   */
  async function _fetchMemoryRelations(
    memoryEntities: GraphEntity[],
    seed: GraphRelation[],
  ): Promise<{ relations: GraphRelation[]; failed: number }> {
    const allRelations: GraphRelation[] = [...seed]

    const results = await Promise.allSettled(
      memoryEntities.map(async (entity) => {
        const parsed = await apiClient.get<Record<string, unknown>>(
          `${getApiBase()}/memory/entities/${entity.id}/relations`,
        )
        return { entity, parsed }
      }),
    )

    for (const result of results) {
      if (result.status === 'rejected') continue

      const { entity, parsed } = result.value
      const data = (parsed as Record<string, unknown>)?.data ?? parsed

      if ((data as Record<string, unknown>)?.related_entities) {
        const related = (data as Record<string, unknown>).related_entities as Record<string, unknown>[]
        for (const rel of related) {
          allRelations.push({
            from: entity.id,
            to: (rel.entity as Record<string, unknown>)?.id as string ?? rel.id as string,
            // #13452: 'related_to' is the canonical spelling; 'relates_to' was
            // the knowledge-base-only variant and is not a memory-graph type.
            type: rel.relation_type as string ?? rel.type as string ?? 'related_to',
            strength: rel.strength as number ?? 1.0,
          })
        }
      } else if ((data as Record<string, unknown>)?.relations) {
        const rels = (data as Record<string, unknown>).relations as GraphRelation[]
        allRelations.push(...rels)
      }
    }

    const failed = results.filter((result) => result.status === 'rejected').length
    return { relations: _dedupeRelations(allRelations), failed }
  }

  // --------------------------------------------------------------------------
  // Public actions
  // --------------------------------------------------------------------------

  /**
   * Why a store could not be read, or '' when the failure carried no message.
   *
   * '' rather than a phrase: the words a reader sees are the view's job, and a
   * composable that invents them puts untranslatable English on screen. The
   * first version here returned `String(error)`, which for `new Error('')` is
   * the literal "Error" -- a reason-shaped string carrying no reason.
   */
  function _reason(error: unknown): string {
    if (error instanceof Error) return error.message.trim()
    return String(error ?? '').trim()
  }

  /** Entities under `.data.entities`, or `.entities` for the flatter shape. */
  function _entitiesOf(payload: unknown): GraphEntity[] {
    const body = payload as Record<string, unknown> | undefined
    const nested = body?.data as Record<string, unknown> | undefined
    return (
      (nested?.entities as GraphEntity[] | undefined)
      ?? (body?.entities as GraphEntity[] | undefined)
      ?? []
    )
  }

  /** The facts section's continuation cursor in a graph response, or null. */
  function _factsCursorOf(payload: unknown): string | null {
    const stats = (payload as { stats?: { sections?: Array<{ key: string; cursor?: string | null }> } } | undefined)
      ?.stats
    return stats?.sections?.find((section) => section.key === 'facts')?.cursor ?? null
  }

  /** The reason a failure carried, or the translated fallback when it carried none (never an empty banner). */
  function _reasonOrFallback(error: unknown, key = 'knowledge.graph.loadFailedNoReason'): string {
    return _reason(error) || (i18n.global.t(key) as string)
  }

  /** Merge a next page into the shown graph; the category tree each response repeats is deduplicated (#20945). */
  function _mergePage(page: unknown, fresh: GraphEntity[]): void {
    entities.value = [...entities.value, ...fresh]
    const body = (page as Record<string, unknown>)?.data as Record<string, unknown> | undefined
    const added = (body?.relations as GraphRelation[] | undefined) ?? []
    relations.value = _dedupeRelations([...relations.value, ...added])
    factsCursor.value = _factsCursorOf(page)
    morePages += 1
  }

  function _requestPage(cursor: string | null): Promise<unknown> {
    return apiClient.call('get', '/api/knowledge_base/multi-source/graph', {
      query: { max_facts: 100, include_buckets: false, cursor },
    })
  }

  async function _readNextFacts(epoch: number): Promise<void> {
    try {
      const requested = factsCursor.value
      const page: unknown = await _requestPage(requested)
      if (epoch !== loadEpoch) return
      const known = new Set(entities.value.map((entity) => entity.id))
      const fresh = _entitiesOf(page).filter((entity) => entity.id && !known.has(entity.id))
      // The server marks a read it could not make as failed; an unmoved cursor with nothing new is the same
      // failure unmarked. Either way keep the graph and the cursor, so a retry reads the same page again.
      const stuck = _factsCursorOf(page) === requested && fresh.length === 0
      if (_factsFailedOf(page) || stuck) throw new Error('')
      _mergePage(page, fresh)
    } catch (error) {
      if (epoch !== loadEpoch) return // a refresh replaced the cursor this read used: its failure is not news
      errorMessage.value = _reasonOrFallback(error, 'knowledge.graph.loadMoreFailedNoReason') // the graph stays shown
      logger.error('Loading more facts failed:', errorMessage.value)
    }
  }

  function loadMoreFacts(): Promise<void> {
    if (moreInFlight?.epoch === loadEpoch) return moreInFlight.promise
    if (!factsCursor.value) return Promise.resolve()
    errorMessage.value = ''
    isLoadingMore.value = true
    const epoch = loadEpoch
    const promise = _readNextFacts(epoch).finally(() => {
      if (epoch !== loadEpoch) return // orphaned by a refresh, which already reset the shared state
      isLoadingMore.value = false
      moreInFlight = null
    })
    moreInFlight = { epoch, promise }
    return promise
  }

  /**
   * Read every store. allSettled, not all: the graph is assembled from independent stores, and
   * `Promise.all` threw away a healthy store's entities whenever the other one failed -- then left the view
   * showing "no entities found", which is a claim about the data rather than about the request (#17612).
   * `_fetchMemoryRelations` settles its per-entity reads for the same reason.
   */
  async function _readSnapshot(): Promise<GraphSnapshot> {
    const [unified, memory, extracted] = await Promise.allSettled([
      apiClient.get<Record<string, unknown>>(
        `${getApiBase()}/knowledge_base/multi-source/graph?max_facts=100&include_categories=true`,
      ),
      apiClient.get<Record<string, unknown>>(`${getApiBase()}/memory/entities/all`),
      readExtractedGraph(),
    ])
    const stored = extracted.status === 'fulfilled' ? extracted.value : undefined

    const unifiedEntities = unified.status === 'fulfilled' ? _entitiesOf(unified.value) : []
    const memoryEntities = memory.status === 'fulfilled' ? _entitiesOf(memory.value) : []

    // Merge entities, avoiding duplicates by ID
    const entityMap = new Map<string, GraphEntity>()
    for (const entity of [...unifiedEntities, ...memoryEntities, ...(stored?.entities ?? [])]) {
      if (entity.id && !entityMap.has(entity.id)) {
        entityMap.set(entity.id, entity)
      }
    }

    // Seed relations from the unified endpoint
    const unifiedBody = unified.status === 'fulfilled'
      ? ((unified.value as Record<string, unknown>)?.data as Record<string, unknown> | undefined)
      : undefined
    let seed = (unifiedBody?.relations as GraphRelation[] | undefined) ?? []

    // Augment with per-entity memory relations when memory has entries
    let relationsFailed = stored?.relationsFailed ?? 0
    if (memoryEntities.length > 0) {
      const read = await _fetchMemoryRelations(memoryEntities, seed)
      seed = read.relations
      relationsFailed += read.failed
    }

    return {
      sources: [
        {
          key: 'unified',
          ok: unified.status === 'fulfilled',
          count: unifiedEntities.length,
          error: unified.status === 'rejected' ? _reason(unified.reason) : '',
        },
        {
          key: 'memory',
          ok: memory.status === 'fulfilled',
          count: memoryEntities.length,
          error: memory.status === 'rejected' ? _reason(memory.reason) : '',
        },
        {
          key: 'extracted',
          ok: extracted.status === 'fulfilled',
          count: stored?.entities.length ?? 0,
          error: extracted.status === 'rejected' ? _reason(extracted.reason) : '',
        },
      ],
      entities: Array.from(entityMap.values()),
      relations: _dedupeRelations([...seed, ...(stored?.relations ?? [])]),
      moreExtracted: stored?.more ?? false,
      cursor: unified.status === 'fulfilled' ? _factsCursorOf(unified.value) : null,
      factsFailed: unified.status === 'fulfilled' && _factsFailedOf(unified.value),
      relationsFailed,
    }
  }

  function _show(snapshot: GraphSnapshot): void {
    factsCursor.value = snapshot.cursor
    moreExtracted.value = snapshot.moreExtracted
    sources.value = snapshot.sources
    entities.value = snapshot.entities
    relations.value = snapshot.relations
  }

  function fetchGraphData(): Promise<void> {
    errorMessage.value = ''
    loadEpoch += 1
    morePages = 0
    cut.clear() // this load's answer is taken as it is
    moreInFlight = null // a next page read of the old epoch is orphaned; its state is not carried over
    isLoadingMore.value = false
    factsCursor.value = null // the old cursor belongs to the graph being replaced: no continuation until the refresh lands
    fullLoad = wrap(async () => {
      _show(await _readSnapshot())

      const failed = sources.value.filter((source) => !source.ok)
      if (failed.length > 0) {
        // Still reported, so the transient banner keeps firing; the durable
        // statement is `sources`, because this message is cleared after five
        // seconds and the screen underneath has to stay true after that.
        errorMessage.value = failed
          .map((source) => `${source.key}: ${source.error || _reasonOrFallback(null)}`)
          .join('; ')
        logger.error('Graph sources failed:', errorMessage.value)
      }

      logger.info(
        `Loaded graph: ${entities.value.length} entities, ${relations.value.length} relations`
        + ` (${sources.value.filter((source) => source.ok).length}/${sources.value.length} stores read)`,
      )
    })
    return fullLoad
  }

  /** Add what one more response holds to *snapshot*; what it already has is not repeated. */
  function _addTo(snapshot: GraphSnapshot, response: unknown): void {
    const known = new Set(snapshot.entities.map((entity) => entity.id))
    const fresh = _entitiesOf(response).filter((entity) => entity.id && !known.has(entity.id))
    const body = (response as Record<string, unknown>)?.data as Record<string, unknown> | undefined
    const added = (body?.relations as GraphRelation[] | undefined) ?? []
    snapshot.entities = [...snapshot.entities, ...fresh]
    snapshot.relations = _dedupeRelations([...snapshot.relations, ...added])
  }

  /** Read the next pages into *snapshot*; false when one of them cannot be read. */
  async function _addPages(snapshot: GraphSnapshot, pages: number): Promise<boolean> {
    for (let page = 0; page < pages && snapshot.cursor; page += 1) {
      const next: unknown = await _requestPage(snapshot.cursor)
      if (_factsFailedOf(next)) return false
      _addTo(snapshot, next)
      snapshot.cursor = _factsCursorOf(next)
    }
    return true
  }

  /** Read by id the shown and named facts the pages did not hold; false when that cannot be read. */
  async function _addNamed(snapshot: GraphSnapshot): Promise<boolean> {
    const held = new Set(snapshot.entities.map((entity) => entity.id))
    const shown = entities.value.filter((entity) => entity.type === 'fact').map((entity) => entity.id)
    const missing = [...new Set([...shown, ...unshown])].filter((id) => !held.has(id))
    for (let start = 0; start < missing.length; start += NAMED_FACTS_PER_REQUEST) {
      const response: unknown = await apiClient.call('post', '/api/knowledge_base/multi-source/graph', {
        body: { ...NAMED_FACTS_REQUEST, fact_ids: missing.slice(start, start + NAMED_FACTS_PER_REQUEST) },
      })
      if (_factsFailedOf(response)) return false
      _addTo(snapshot, response)
    }
    return true
  }

  /** One complete read of what is shown, or null when part of what could be read before cannot be now. */
  async function _readShownAgain(pages: number): Promise<GraphSnapshot | null> {
    const snapshot = await _readSnapshot()
    const readBefore = new Set(sources.value.filter((source) => source.ok).map((source) => source.key))
    if (snapshot.sources.some((source) => !source.ok && readBefore.has(source.key))) return null
    if (snapshot.factsFailed || snapshot.relationsFailed > 0) return null
    return (await _addPages(snapshot, pages)) && (await _addNamed(snapshot)) ? snapshot : null
  }

  /** A next page a person asked for is merged first, never thrown away. */
  async function _settled(): Promise<void> {
    await fullLoad
    while (moreInFlight) await moreInFlight.promise
  }

  /** Add to *snapshot* the shown fact links its answer lacks and no event removed. */
  function _keepFactLinks(snapshot: GraphSnapshot, removed: readonly string[]): void {
    const facts = new Set(snapshot.entities.filter((entity) => entity.type === 'fact').map((entity) => entity.id))
    const held = relations.value.filter(
      (link) => facts.has(link.from) && facts.has(link.to) && !removed.some((id) => _names(id, link)),
    )
    snapshot.relations = _dedupeRelations([...snapshot.relations, ...held])
  }

  async function reloadGraph(
    namedFacts: readonly string[] = [],
    linkChanges: readonly LinkChange[] = [],
  ): Promise<void> {
    namedFacts.forEach((id) => unshown.add(id))
    linkChanges.forEach(({ id, removed }) => (removed ? cut.add(id) : cut.delete(id)))
    await _settled()
    const epoch = loadEpoch
    const pages = morePages
    const named = [...unshown]
    try {
      const snapshot = await _readShownAgain(pages)
      if (!snapshot) {
        logger.warn('The changed graph could not be read; what is shown is kept')
        return
      }
      await _settled()
      if (epoch !== loadEpoch) return reloadGraph() // a full load replaced the graph meanwhile
      if (pages !== morePages) return reloadGraph() // a page was added meanwhile
      named.forEach((id) => unshown.delete(id))
      const removed = [...cut]
      _keepFactLinks(snapshot, removed)
      removed.forEach((id) => cut.delete(id))
      _show(snapshot)
    } catch (error) {
      logger.warn('Reading the changed graph failed', error)
    }
  }

  /**
   * POST a new entity to /memory/entities, push it into the local entity list,
   * and return the created entity.
   */
  async function createGraphEntity(
    payload: NewEntityPayload,
  ): Promise<GraphEntity | null> {
    const observations = payload.observations
      .split('\n')
      .map((o) => o.trim())
      .filter((o) => o.length > 0)

    const parsed = await apiClient.post<Record<string, unknown>>(
      `${getApiBase()}/memory/entities`,
      {
        name: payload.name,
        entity_type: payload.type,
        observations,
      },
    )

    const data = (parsed as Record<string, unknown>)?.data ?? parsed
    let created: GraphEntity | null = null

    if ((data as GraphEntity)?.id && (data as GraphEntity)?.name) {
      created = data as GraphEntity
    } else if ((data as Record<string, unknown>)?.entity) {
      created = (data as Record<string, unknown>).entity as GraphEntity
    }

    if (created) {
      entities.value = [...entities.value, created]
    }

    return created
  }

  // --------------------------------------------------------------------------
  // Return
  // --------------------------------------------------------------------------

  return {
    entities: readonly(entities) as Readonly<Ref<GraphEntity[]>>,
    relations: readonly(relations) as Readonly<Ref<GraphRelation[]>>,
    isLoading: readonly(isLoading),
    isLoadingMore: readonly(isLoadingMore),
    errorMessage,
    sources: readonly(sources) as Readonly<Ref<GraphSourceOutcome[]>>,
    fetchGraphData,
    reloadGraph,
    createGraphEntity,
    hasMoreExtracted: readonly(moreExtracted),
    hasMoreFacts: computed(() => factsCursor.value !== null),
    loadMoreFacts,
  }
}
