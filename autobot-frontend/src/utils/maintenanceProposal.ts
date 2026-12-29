// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Knowledge maintenance deletes only propose (#21383): nothing is removed until an administrator approves it.
 * This is the one reader of what those four routes answer, and the one clean-up call.
 */
import apiClient from '@/utils/ApiClient'
import { isPendingApproval } from '@/utils/pendingApproval'

export interface CleanupOptions {
  removeEmpty: boolean
  removeOrphanedTags: boolean
  fixMetadata: boolean
}

export interface MaintenanceReply {
  status?: string | null
  message?: string | null
  approval_id?: string | null
  approval_status?: string | null
  proposed_count?: number | null
  remaining_count?: number | null
  differing_count?: number | null
  not_checked_count?: number | null
  preserved_count?: number | null
  differing_content_count?: number | null
}

export interface MaintenanceOutcome {
  /**
   * `waiting` and `sentBack`: an earlier proposal is not decided yet, and this request changed nothing.
   * A `sentBack` one was returned for revision, so the approvals page does not list it.
   */
  state: 'proposed' | 'waiting' | 'sentBack' | 'nothing'
  proposed: number
  remaining: number
  differing: number
  notChecked: number
  preserved: number
  differingContent: number
}

function stateOf(reply: MaintenanceReply): MaintenanceOutcome['state'] {
  if (isPendingApproval(reply) && reply.approval_id) {
    // Only the answer about an earlier proposal compares it with what is found now.
    if (reply.differing_count == null) return 'proposed'
    return reply.approval_status === 'revision_requested' ? 'sentBack' : 'waiting'
  }
  if (reply.status === 'success') return 'nothing'
  // Empty when the server gave no reason: the page then shows its own translated text.
  throw new Error(reply.message ?? '')
}

export function readMaintenanceReply(reply: MaintenanceReply): MaintenanceOutcome {
  const notChecked = reply.not_checked_count ?? 0
  return {
    state: stateOf(reply),
    proposed: reply.proposed_count ?? 0,
    remaining: reply.remaining_count ?? 0,
    differing: reply.differing_count ?? 0,
    notChecked,
    // For orphans the preserved facts are the unchecked ones, sent under both names: count them once.
    preserved: Math.max(0, (reply.preserved_count ?? 0) - notChecked),
    differingContent: reply.differing_content_count ?? 0,
  }
}

const EVERY_FIX: CleanupOptions = { removeEmpty: true, removeOrphanedTags: true, fixMetadata: true }

export function postKnowledgeCleanup(options: CleanupOptions, dryRun: boolean) {
  return apiClient.call('post', '/api/knowledge-maintenance/cleanup', {
    body: {
      remove_empty: options.removeEmpty,
      remove_orphaned_tags: options.removeOrphanedTags,
      fix_metadata: options.fixMetadata,
      dry_run: dryRun,
    },
  })
}

export async function requestKnowledgeCleanup(options: CleanupOptions = EVERY_FIX): Promise<MaintenanceOutcome> {
  return readMaintenanceReply(await postKnowledgeCleanup(options, false))
}
