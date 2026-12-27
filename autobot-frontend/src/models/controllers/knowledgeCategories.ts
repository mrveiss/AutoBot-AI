// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The one read of the knowledge categories into the store (#22501, #22356). It is secondary to the entries, so it
 * never rejects and never touches their loading flag; what it could not read is recorded in `useKnowledgeListStatus`,
 * where the screens that show categories say so.
 */
import { useKnowledgeListStatus } from '@/stores/useKnowledgeListStatus'
import { useKnowledgeStore } from '@/stores/useKnowledgeStore'
import type { KnowledgeCategoryEntry } from '@/models/repositories/KnowledgeRepository'
import { knowledgeRepository } from '@/models/repositories/KnowledgeRepository'
import { generateCategoryId } from '@/utils/ChatIdGenerator'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('knowledgeCategories')

/** Only the newest read may write: reads can overlap, and a slow one can end after a later one. */
let newestRead = 0
let newest: Promise<void> = Promise.resolve()

function storeCategories(rows: KnowledgeCategoryEntry[], degraded: boolean): void {
  const store = useKnowledgeStore()
  const shownCount = (name: string) => store.categories.find((c) => c.name === name)?.documentCount ?? 0
  store.categories = rows.map((row) => ({
    id: row.id ?? generateCategoryId(),
    name: row.name,
    description: `Documents related to ${row.name}`,
    // A degraded answer names the categories but counts them all as 0; keep the count already shown.
    documentCount: degraded ? shownCount(row.name) : (row.count ?? 0),
    updatedAt: new Date(),
  }))
}

async function readAs(read: number): Promise<void> {
  const listStatus = useKnowledgeListStatus()
  try {
    const { rows, degraded } = await knowledgeRepository.getCategories()
    if (read !== newestRead) return newest
    if (rows.length > 0 || !degraded) storeCategories(rows, degraded)
    listStatus.categoriesRead(degraded)
  } catch (error: unknown) {
    logger.error('Failed to load categories:', error)
    if (read !== newestRead) return newest
    listStatus.categoriesRead(true)
  }
}

/** Settles when the categories are in the store: a read that a later one overtook waits for the later one (#23995). */
export function readCategories(): Promise<void> {
  newest = readAs(++newestRead)
  return newest
}
