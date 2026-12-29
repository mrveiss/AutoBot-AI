// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #21383: maintenance deletes only propose. One reader for their answers, one clean-up call with a body.

import { describe, it, expect, beforeEach, vi } from 'vitest'

const { mockCall } = vi.hoisted(() => ({ mockCall: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { call: mockCall } }))

import { readMaintenanceReply, requestKnowledgeCleanup } from '../maintenanceProposal'
import { KnowledgeRepository } from '@/models/repositories/KnowledgeRepository'

const PENDING = {
  status: 'pending_approval',
  approval_id: 'a-1',
  approval_status: 'pending',
  proposed_count: 3,
  remaining_count: 2,
  differing_count: null,
  preserved_count: 1,
}

describe('readMaintenanceReply', () => {
  it('reads a new proposal', () => {
    expect(readMaintenanceReply(PENDING)).toMatchObject({ state: 'proposed', proposed: 3, remaining: 2, preserved: 1 })
  })

  it('tells an already waiting proposal apart, also when nothing differs', () => {
    const reply = { ...PENDING, remaining_count: null, differing_count: 0 }
    expect(readMaintenanceReply(reply)).toMatchObject({ state: 'waiting', proposed: 3, differing: 0 })
  })

  it('tells a proposal sent back for revision from a pending one', () => {
    const reply = { ...PENDING, differing_count: 0, approval_status: 'revision_requested' }
    expect(readMaintenanceReply(reply).state).toBe('sentBack')
  })

  it('counts unchecked orphans once, though the answer names them twice', () => {
    const reply = { ...PENDING, preserved_count: 4, not_checked_count: 4 }
    expect(readMaintenanceReply(reply)).toMatchObject({ notChecked: 4, preserved: 0 })
  })

  it('reads "nothing to remove"', () => {
    const reply = { status: 'success', proposed_count: 0, message: 'Nothing to remove', not_checked_count: 4 }
    expect(readMaintenanceReply(reply)).toMatchObject({ state: 'nothing', proposed: 0, notChecked: 4 })
  })

  it('throws on an error answer and on a pending answer without an approval', () => {
    expect(() => readMaintenanceReply({ status: 'error', message: 'Cleanup operation failed' })).toThrow(
      'Cleanup operation failed',
    )
    expect(() => readMaintenanceReply({ status: 'pending_approval' })).toThrow()
  })
})

describe('the clean-up request', () => {
  const BODY = { remove_empty: true, remove_orphaned_tags: true, fix_metadata: true, dry_run: false }

  beforeEach(() => {
    vi.clearAllMocks()
    mockCall.mockResolvedValue(PENDING)
  })

  it('sends the body the route needs', async () => {
    await requestKnowledgeCleanup()
    expect(mockCall).toHaveBeenCalledWith('post', '/api/knowledge-maintenance/cleanup', { body: BODY })
  })

  it('is what the repository sends', async () => {
    const outcome = await new KnowledgeRepository().cleanupKnowledge()
    expect(mockCall).toHaveBeenCalledWith('post', '/api/knowledge-maintenance/cleanup', { body: BODY })
    expect(outcome.state).toBe('proposed')
  })
})
