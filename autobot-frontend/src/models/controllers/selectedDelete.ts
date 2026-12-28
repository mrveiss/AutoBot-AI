// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * "Delete selected" in the knowledge list (#21886, #21383): propose the deletion of exactly the selected documents.
 *
 * The backend only files a proposal for approval; the rows stay until a human approves it and the approved action's
 * completion event reports `done`, then the list drops them and re-reads once (see `approvedDeleteWatch`). Split out of
 * `KnowledgeController`, a grandfathered file that may not grow.
 */
import i18n from '@/i18n'
import { knowledgeRepository } from '@/models/repositories/KnowledgeRepository'
import { watchApprovedDelete } from './approvedDeleteWatch'

/** The most facts one proposal may name (`CollectionFactsRequest.fact_ids`, `max_items=500`). */
export const MAX_SELECTED_DELETE = 500

export interface SelectedDeleteHooks {
  notify: (message: string) => void
  fail: (message: string) => void
  dropRows: (documentIds: string[]) => void
  resync: () => Promise<void>
}

export async function proposeSelectedDelete(documentIds: string[], hooks: SelectedDeleteHooks): Promise<void> {
  if (documentIds.length === 0) {
    hooks.notify(i18n.global.t('knowledge.entries.deleteNothingSelected'))
    return
  }
  if (documentIds.length > MAX_SELECTED_DELETE) {
    hooks.notify(i18n.global.t('knowledge.entries.deleteTooMany', { max: MAX_SELECTED_DELETE }))
    return
  }
  try {
    const reply = await knowledgeRepository.bulkDeleteDocuments(documentIds)
    watchApprovedDelete(
      reply.approval_id,
      () => {
        hooks.dropRows(documentIds)
        // A list read already in flight when the rows went may carry them: the controller queues this one re-read
        // behind it, so the deleted rows cannot reappear.
        void hooks.resync()
      },
      () => void hooks.resync(),
    )
    hooks.notify(i18n.global.t('knowledge.entries.deleteProposed'))
  } catch (error: unknown) {
    const message = error instanceof Error ? error.message : i18n.global.t('knowledge.entries.deleteUnknownError')
    hooks.fail(i18n.global.t('knowledge.entries.deleteProposeFailed', { message }))
    throw error
  }
}
