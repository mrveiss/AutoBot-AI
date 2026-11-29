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
import { getApiBase } from '@/config/ssot-config'
import type { KnowledgeDocument } from '@/stores/useKnowledgeStore'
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

type GetJson = <T>(url: string) => Promise<{ data: T }>
type PostJson = <T>(url: string, body: unknown) => Promise<{ data: T }>

function parseFactMetadata(raw: unknown): Record<string, unknown> {
  if (typeof raw !== 'string') return raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  try {
    const parsed: unknown = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : {}
  } catch {
    return {}
  }
}

function categoryFactToDocument(fact: CategoryFactRow): KnowledgeDocument {
  return factToDocument(fact.id, {
    key: `fact:${fact.id}`,
    content: fact.content ?? '',
    metadata: parseFactMetadata(fact.metadata),
    created_at: fact.timestamp ?? '',
  })
}

/** Follow the facts route's `has_more` / `offset` pagination, bounded by ENTRIES_MAX_PAGES. */
async function getCategoryFacts(get: GetJson, factsUrl: string, category: string): Promise<CategoryFactRow[]> {
  const facts: CategoryFactRow[] = []
  let offset = 0
  for (let page = 0; page < ENTRIES_MAX_PAGES; page++) {
    const { data } = await get<CategoryFactsBody>(`${factsUrl}?limit=${CATEGORY_FACTS_PAGE_SIZE}&offset=${offset}`)
    const batch = data?.facts ?? []
    facts.push(...batch)
    if (!data?.has_more || batch.length === 0) return facts
    offset += batch.length
  }
  logger.warn(`Category "${category}" facts truncated: stopped after ${ENTRIES_MAX_PAGES} pages while has_more was still true`)
  return facts
}

/** True for the ApiRepository error of a 404 response (message `HTTP 404: ...`, see describeFailedResponse). */
function isNotFound(error: unknown): boolean {
  const status = (error as { status?: unknown } | null)?.status
  return status === 404 || (error instanceof Error && /^HTTP 404\b/.test(error.message))
}

/** Resolve a category-tree path to its id; the route answers 404 for a path with no category. */
async function resolveCategoryId(get: GetJson, base: string, path: string): Promise<string | undefined> {
  try {
    const found = await get<{ category?: { id?: string } | null }>(`${base}/path/${path}`)
    return found.data?.category?.id || undefined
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
export async function fetchCategoryDocuments(get: GetJson, category: string): Promise<KnowledgeDocument[]> {
  const base = `${getApiBase()}/knowledge_base/categories`
  const path = category.split('/').map(encodeURIComponent).join('/')
  const categoryId = await resolveCategoryId(get, base, path)
  if (!categoryId) return []
  const facts = await getCategoryFacts(get, `${base}/${encodeURIComponent(categoryId)}/facts`, category)
  return facts.map(categoryFactToDocument)
}

/** Unique titles of the documents relevant to `query`; the route rejects a context under the minimum length. */
export async function fetchSearchSuggestions(post: PostJson, query: string, limit: number): Promise<string[]> {
  const context = query.trim()
  if (context.length < SUGGESTION_MIN_QUERY_LENGTH) return []
  try {
    const { data } = await post<{ suggestions?: Array<{ title?: unknown }> | null }>(
      `${getApiBase()}/knowledge_base/suggestions/context`,
      { context, limit: Math.min(Math.max(limit, 1), SUGGESTION_MAX_LIMIT) },
    )
    const titles = (data?.suggestions ?? []).map(item => item?.title)
    return [...new Set(titles.filter((t): t is string => typeof t === 'string' && t.length > 0))]
  } catch (error) {
    logger.debug('Search suggestions unavailable, showing none:', error)
    return [] // suggestions are best-effort: an unavailable endpoint shows none
  }
}
