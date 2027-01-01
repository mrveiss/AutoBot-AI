// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// One answer of `GET /api/audit/integrity`, typed by the generated contract, so a field that the route adds, drops or
// renames fails the type check here. Shared by the tests and stories of the audit chain card (#22006).

import type { AuditChainReport, AuditChainStatus } from '@/composables/useAuditApi'

export function chainReport(changes: Partial<AuditChainReport> = {}): AuditChainReport {
  return {
    ok: true,
    checked_at: '2026-12-27T10:00:00+00:00',
    rows_checked: 1200,
    chain_started: true,
    head_seq: 1200,
    head_hash: 'a'.repeat(64),
    pre_chain_count: 34,
    unchained_count: 34,
    from_seq: 1,
    findings: [],
    tail_check: 'matched',
    mark_rebuilt_at: null,
    finding_counts: {},
    this_process_only: false,
    ...changes,
  }
}

export function chainStatus(last: AuditChainReport | null = chainReport()): AuditChainStatus {
  return { last_result: last, head_seq: 1200, head_hash: 'a'.repeat(64) }
}

/** A failed check: an entry that was changed, and entries cut from the end, which are no longer there to show. */
export function failedReport(): AuditChainReport {
  return chainReport({
    ok: false,
    tail_check: 'broken',
    findings: [
      { kind: 'modified_row', seq: 17, detail: 'row_hash does not match the stored columns' },
      { kind: 'truncated_tail', seq: 1201, detail: '3 row(s) removed from the end' },
    ],
    finding_counts: { modified_row: 1, truncated_tail: 1 },
  })
}
