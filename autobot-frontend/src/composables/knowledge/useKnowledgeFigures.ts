// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The figures of Knowledge Health (#23995). The screen, the export and the report all read them here.
 *
 * Totals, types and sizes come from the detailed statistics, so they do not depend on whether the entries were
 * listed before. Tags and recent changes need the entries themselves: `entries` says whether those were read, and
 * until then their figures are not a fact.
 */
import { computed } from 'vue'
import type { DetailedKnowledgeStats } from '@/models/repositories/KnowledgeRepository'
import { useKnowledgeListStatus } from '@/stores/useKnowledgeListStatus'
import { useKnowledgeStore, type KnowledgeDocument } from '@/stores/useKnowledgeStore'

export type ReadState = 'pending' | 'read' | 'unread'

const TOP_CATEGORIES = 5
const POPULAR_TAGS = 30
const RECENT_CHANGES = 10
const WEEK_DAYS = 7

export interface TagFigure {
  name: string
  count: number
  /** Font size in rem. */
  size: number
}

function tagFigures(documents: KnowledgeDocument[]): TagFigure[] {
  const counts = new Map<string, number>()
  for (const doc of documents) for (const tag of doc.tags) counts.set(tag, (counts.get(tag) ?? 0) + 1)
  const most = Math.max(...counts.values(), 1)
  const range = most - 1 || 1
  return [...counts]
    .sort((a, b) => b[1] - a[1])
    .slice(0, POPULAR_TAGS)
    .map(([name, count]) => ({ name, count, size: 0.8 + ((count - 1) / range) * 1.2 }))
}

/** The type of a document as the server names it, for display: `man_page` becomes `Man page`. */
export const typeLabel = (type: string): string => (type.charAt(0).toUpperCase() + type.slice(1)).replace(/_/g, ' ')

const TYPE_COLORS: Record<string, string> = {
  document: 'var(--color-info)',
  webpage: 'var(--color-success)',
  api: 'var(--color-warning)',
  upload: 'var(--chart-purple)',
}
export const typeColor = (type: string): string => (Object.hasOwn(TYPE_COLORS, type) ? TYPE_COLORS[type] : 'var(--text-tertiary)')

const percent = (part: number, whole: number) => (whole ? (part / whole) * 100 : 0)

/** Totals, types and sizes, as the server counted them. */
function useTotals(detail: () => Partial<DetailedKnowledgeStats> | null) {
  const store = useKnowledgeStore()
  const documentsByType = computed<Record<string, number>>(() => detail()?.type_breakdown ?? {})
  const documentCount = computed(() => Object.values(documentsByType.value).reduce((sum, count) => sum + count, 0))
  // The categories hold more than the documents counted here (the indexed manuals), so they have a total of their own.
  const categorised = computed(() => store.categories.reduce((sum, category) => sum + category.documentCount, 0))
  return {
    documentCount,
    documentsByType,
    typeShare: (count: number) => percent(count, documentCount.value),
    categoryShare: (count: number) => percent(count, categorised.value),
    totalStorageSize: computed(() => detail()?.size_metrics?.total_content_size ?? 0),
    avgDocSize: computed(() => detail()?.size_metrics?.average_fact_size ?? 0),
    avgDocsPerCategory: computed(() => (store.categoryCount ? Math.round(categorised.value / store.categoryCount) : 0)),
    topCategories: computed(() =>
      [...store.categories].sort((a, b) => b.documentCount - a.documentCount).slice(0, TOP_CATEGORIES),
    ),
    maxCategoryCount: computed(() => Math.max(...store.categories.map((c) => c.documentCount), 1)),
  }
}

/** Tags and recent changes, from the entries the server listed. */
function useEntryFigures() {
  const store = useKnowledgeStore()
  const listStatus = useKnowledgeListStatus()
  return {
    entries: computed<ReadState>(() => {
      if (listStatus.read) return 'read'
      return listStatus.stale && !store.isLoading ? 'unread' : 'pending'
    }),
    uniqueTags: computed(() => store.allTags.length),
    avgTagsPerDoc: computed(() => {
      const tags = store.documents.reduce((sum, doc) => sum + doc.tags.length, 0)
      return (store.documents.length ? tags / store.documents.length : 0).toFixed(1)
    }),
    popularTags: computed(() => tagFigures(store.documents)),
    latestDocuments: computed(() =>
      [...store.documents].sort((a, b) => new Date(b.updatedAt).getTime() - new Date(a.updatedAt).getTime()).slice(0, RECENT_CHANGES),
    ),
    addedThisWeek: computed(() => {
      const since = new Date()
      since.setDate(since.getDate() - WEEK_DAYS)
      return store.documents.filter((doc) => new Date(doc.createdAt) > since).length
    }),
  }
}

export function useKnowledgeFigures(detail: () => Partial<DetailedKnowledgeStats> | null) {
  return { ...useTotals(detail), ...useEntryFigures() }
}
