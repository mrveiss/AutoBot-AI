// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Category documents and search suggestions on the routes the backend serves (#22613).
 *
 * The earlier `/categories/{name}/documents` and `GET /suggestions?query=` routes do not exist.
 * Category documents compose two routes of autobot-backend/api/knowledge_categories.py:
 * GET `/categories/path/{path}` resolves the category path (a top-level category's path is its
 * name) to an id, then GET `/categories/{category_id}/facts` pages its facts. Suggestions use
 * POST `/suggestions/context` (api/knowledge_suggestions.py `suggest_by_context`), whose ranked
 * document titles are the suggestions.
 */
import { isHttpError } from '@autobot/ui'
import type { KnowledgeDocument } from '@/stores/useKnowledgeStore'
import type { components } from '@/types/generated/api'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { ENTRIES_MAX_PAGES, factToDocument } from './knowledgeFactMapping'

const logger = createLogger('knowledgeServedRoutes')

/** Bounds of POST /knowledge_base/suggestions/context (ContextSuggestionsRequest: context min_length, limit le). */
export const SUGGESTION_MIN_QUERY_LENGTH = 10
export const SUGGESTION_MAX_LIMIT = 20
/** GET /knowledge_base/categories/{id}/facts accepts limit <= 500. */
export const CATEGORY_FACTS_PAGE_SIZE = 500

/** One fact hash from the category facts route: `metadata` is a JSON string, `timestamp` is ISO-8601. */
interface CategoryFactRow {
  id: string
  content?: string
  metadata?: unknown
  timestamp?: string
}
interface CategoryFactsBody {
  facts?: CategoryFactRow[]
  has_more?: boolean
}

type ContextSuggestionsRequest = components['schemas']['ContextSuggestionsRequest']

/** A fact whose `metadata` string is not a JSON object; carries the fact id so the caller can act on it. */
export class FactMetadataDecodeError extends Error {
  constructor(
    readonly factId: string,
    options?: { cause?: unknown }
  ) {
    super(`Fact "${factId}" has malformed metadata (not a JSON object)`, options)
    this.name = 'FactMetadataDecodeError'
  }
}

/** Absent metadata is `{}`; present-but-undecodable metadata throws, so the two stay distinguishable. */
function parseFactMetadata(factId: string, raw: unknown): Record<string, unknown> {
  if (raw === undefined || raw === null || raw === '') return {}
  if (typeof raw === 'object') return raw as Record<string, unknown>
  let parsed: unknown
  try {
    parsed = typeof raw === 'string' ? JSON.parse(raw) : undefined
  } catch (cause) {
    logger.warn(`Fact "${factId}" metadata is not valid JSON`)
    throw new FactMetadataDecodeError(factId, { cause })
  }
  if (!parsed || typeof parsed !== 'object') throw new FactMetadataDecodeError(factId)
  return parsed as Record<string, unknown>
}

function categoryFactToDocument(fact: CategoryFactRow): KnowledgeDocument {
  return factToDocument(fact.id, {
    key: `fact:${fact.id}`,
    content: fact.content ?? '',
    metadata: parseFactMetadata(fact.id, fact.metadata),
    created_at: fact.timestamp ?? '',
  })
}

/** Follow the facts route's `has_more` / `offset` pagination, bounded by ENTRIES_MAX_PAGES. */
async function getCategoryFacts(categoryId: string, category: string): Promise<CategoryFactRow[]> {
  const facts: CategoryFactRow[] = []
  let offset = 0
  for (let page = 0; page < ENTRIES_MAX_PAGES; page++) {
    const data = (await apiClient.call('get', '/api/knowledge_base/categories/{category_id}/facts', {
      path: { category_id: categoryId },
      query: { limit: CATEGORY_FACTS_PAGE_SIZE, offset },
    })) as CategoryFactsBody | undefined
    const batch = data?.facts ?? []
    facts.push(...batch)
    if (!data?.has_more) return facts
    // The route filters quarantined facts after slicing the window, so a window can come back short
    // or empty while has_more is true: follow has_more and step by the requested size, not the kept count.
    offset += CATEGORY_FACTS_PAGE_SIZE
  }
  logger.warn(
    `Category "${category}" facts truncated: stopped after ${ENTRIES_MAX_PAGES} pages ` +
      'while has_more was still true'
  )
  return facts
}

/** True for the client's HttpError of a 404 response (`status` is set from the response, see HttpError). */
function isNotFound(error: unknown): boolean {
  return isHttpError(error) && error.status === 404
}

/**
 * Resolve a category-tree path to its id; the route answers 404 for a path with no category. The
 * client encodes the whole path as one segment (`a/b` -> `a%2Fb`); the server decodes it back to `a/b`
 * before routing, so the route's `{path:path}` converter still receives the nested path.
 */
async function resolveCategoryId(path: string): Promise<string | undefined> {
  try {
    const found = await apiClient.call('get', '/api/knowledge_base/categories/path/{path}', { path: { path } })
    return (found?.category as { id?: string } | null | undefined)?.id || undefined
  } catch (error) {
    if (isNotFound(error)) return undefined
    throw error
  }
}

/**
 * Documents of the category at tree path `category`: the facts assigned to that category-tree node
 * (via POST /facts/{id}/category). It is NOT a match on a fact's `metadata.category` string, and a
 * nested category is passed as its full path (`parent/child`). A path with no category (404) or an
 * empty result yields none; any other error propagates.
 */
export async function fetchCategoryDocuments(category: string): Promise<KnowledgeDocument[]> {
  const categoryId = await resolveCategoryId(category)
  if (!categoryId) return []
  const facts = await getCategoryFacts(categoryId, category)
  return facts.map(categoryFactToDocument)
}

/** Unique titles of the documents relevant to `query`; the route rejects a context under the minimum length. */
export async function fetchSearchSuggestions(query: string, limit: number): Promise<string[]> {
  const context = query.trim()
  if (context.length < SUGGESTION_MIN_QUERY_LENGTH) return []
  // A failed request propagates: it must stay distinguishable from a successful empty result.
  // The route applies the schema defaults of the other request fields (recency, min score, snippet length).
  const body = { context, limit: Math.min(Math.max(limit, 1), SUGGESTION_MAX_LIMIT) } as ContextSuggestionsRequest
  const data = await apiClient.call('post', '/api/knowledge_base/suggestions/context', { body })
  const titles = ((data?.suggestions ?? []) as Array<{ title?: unknown } | null>).map(item => item?.title)
  return [...new Set(titles.filter((t): t is string => typeof t === 'string' && t.length > 0))]
}
