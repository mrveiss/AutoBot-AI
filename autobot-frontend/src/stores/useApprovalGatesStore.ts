// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The approvals waiting for the signed-in person, from any page (#20917).
 *
 * One list, `GET /api/approval-gates/pending` (the server scopes it to the viewer). A live event on
 * the `global` channel is only a reason to ask again: the payload is never merged into the list. So is the
 * server saying that events may be missing. The route answers one page at a time, so all pages are read,
 * up to a bound; `truncated` says when the bound was reached (#20487).
 */
import { ref, computed } from 'vue'
import { defineStore } from 'pinia'
import { useApiClient } from '@/plugins/api'
import liveEventService, { type LiveEvent } from '@/services/LiveEventService'
import { createLogger } from '@/utils/debugUtils'
import type { components } from '@/types/generated/api'
import { readDecisionFailure, versionBody, type DecisionOutcome, type Versioned } from '@/utils/approvalVersion'

const logger = createLogger('useApprovalGatesStore')

export type PendingApproval = Versioned<components['schemas']['ApprovalGateResponse']>
export type ApprovalVerb = 'approve' | 'reject'

const PENDING_ENDPOINT = '/api/approval-gates/pending'
const GLOBAL_CHANNEL = 'global'
const PAGE_SIZE = 1000 // the route's maximum
const MAX_PAGES = 5
/** The most pending approvals one read takes. */
export const PENDING_READ_LIMIT = PAGE_SIZE * MAX_PAGES
/** Every event that changes what is pending: a new gate, or one decided, withdrawn or expired. */
const REFETCH_EVENTS = new Set([
  'approval_pending',
  'approval_approved',
  'approval_rejected',
  'approval_revision_requested',
  'approval_withdrawn',
  'approval_expired',
])

export const useApprovalGatesStore = defineStore('approvalGates', () => {
  const pending = ref<PendingApproval[]>([])
  const loadFailed = ref(false)
  const truncated = ref(false)
  const deciding = ref<Set<string>>(new Set())
  const count = computed(() => pending.value.length)
  let unsubscribe: (() => void) | null = null

  // Only the newest read writes; `stop` revokes the one in flight, so a late answer cannot refill a signed-out list.
  let loadSeq = 0
  let latest: Promise<void> = Promise.resolve()
  let reading = 0

  /** Resolves when the newest read has settled, so a superseded caller still sees a current list. */
  function load(): Promise<void> {
    latest = read(++loadSeq)
    return latest
  }

  /** Every page of the list; null when a newer read or `stop` superseded this one on the way. */
  async function readPages(mine: number): Promise<{ rows: PendingApproval[]; more: boolean } | null> {
    const byId = new Map<string, PendingApproval>() // a new arrival shifts the pages and repeats a row
    for (let page = 0; page < MAX_PAGES; page++) {
      const query = `limit=${PAGE_SIZE}&offset=${page * PAGE_SIZE}`
      const rows = await useApiClient().get<PendingApproval[]>(`${PENDING_ENDPOINT}?${query}`)
      if (mine !== loadSeq) return null
      rows.forEach((row) => byId.set(row.id, row))
      if (rows.length < PAGE_SIZE) return { rows: [...byId.values()], more: false }
    }
    return { rows: [...byId.values()], more: true }
  }

  async function read(mine: number): Promise<void> {
    reading++
    try {
      const result = await readPages(mine)
      if (!result) return latest
      pending.value = result.rows
      truncated.value = result.more
      loadFailed.value = false
    } catch (err) {
      if (mine !== loadSeq) return latest
      loadFailed.value = true
      logger.error('Failed to load pending approvals', err)
    } finally {
      reading--
    }
  }

  /** `version` is the `content_version` of the row the person was reading when they clicked (#23882). */
  async function decide(id: string, verb: ApprovalVerb, version?: string | null): Promise<DecisionOutcome> {
    deciding.value = new Set(deciding.value).add(id)
    try {
      await useApiClient().post(`/api/approval-gates/${id}/${verb}`, versionBody(version))
      await load()
      return 'done'
    } catch (err) {
      logger.error('Approval decision failed', err)
      return await onRefusal(id, err)
    } finally {
      const next = new Set(deciding.value)
      next.delete(id)
      deciding.value = next
    }
  }

  /** Put a changed row in place, or read the list again; nothing is ever decided again from here. */
  async function onRefusal(id: string, err: unknown): Promise<DecisionOutcome> {
    const failure = readDecisionFailure<PendingApproval>(err)
    if (failure.outcome === 'changed') {
      pending.value = pending.value.map((row) => (row.id === id ? failure.current : row))
      // A read still out was asked before this refusal and may carry the old row: a newer one supersedes it,
      // and settles `loadFailed` and any caller waiting on the older one.
      if (reading > 0) void load()
    }
    if (failure.outcome === 'settled') await load()
    return failure.outcome
  }

  function onEvent(event: LiveEvent): void {
    if (REFETCH_EVENTS.has(event.event_type)) void load()
  }

  /** Load the list and keep it current; safe to call again. */
  async function start(): Promise<void> {
    if (!unsubscribe) {
      const offEvents = liveEventService.subscribe(GLOBAL_CHANNEL, onEvent)
      const offResync = liveEventService.onResync(GLOBAL_CHANNEL, () => void load())
      unsubscribe = () => {
        offEvents()
        offResync()
      }
    }
    await load()
  }

  function stop(): void {
    unsubscribe?.()
    unsubscribe = null
    loadSeq++
    latest = Promise.resolve()
    pending.value = []
    loadFailed.value = false
    truncated.value = false
  }

  return { pending, count, loadFailed, truncated, deciding, load, decide, start, stop }
})
