// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Which version of an approval a person decided on, and what a refusal about it says (#23882).
 *
 * A page sends the version whenever the row has one; which requests require it is the backend's call.
 */
import { isHttpError } from '@autobot/ui'

/** `content_version` and `removes_data` are not in the generated `api.ts` yet; drop this extension once they are. */
export type Versioned<T> = T & { content_version?: string | null; removes_data?: boolean | null }

export type DecisionFailure<T> =
  /** The content changed and the request still waits: show `current` and wait for a new click. */
  | { outcome: 'changed'; current: T }
  /** It changed and no longer waits (decided, withdrawn): read the list again. */
  | { outcome: 'settled' }
  /** The decision named no version and needs one: the person has to reload the page. */
  | { outcome: 'reload' }
  /** The request can no longer be carried out: `reason` is the server's fixed code (#24664). */
  | { outcome: 'blocked'; reason: string }
  | { outcome: 'failed' }

export type DecisionOutcome = 'done' | DecisionFailure<unknown>['outcome']

/** Mirrors the backend's DESTRUCTIVE_APPROVAL_TYPES. */
export const DESTRUCTIVE_APPROVAL_TYPES: readonly string[] = ['destructive_action', 'project_disposal']

/** Types the backend carries out on approval, by type alone: the keys of `_ON_APPROVED` in
 * `llc/services/approval_hooks.py`. `repo_tests/approval_type_lists_parity_23882_test.py` holds the two equal. */
export const TYPES_RUN_ON_APPROVAL: readonly string[] = ['hire', 'budget_override', 'sprint_close']

/** A request that runs something or destroys something is approved only after its details were opened. */
export function needsDetails(type: string, content: Record<string, unknown> | null | undefined): boolean {
  return TYPES_RUN_ON_APPROVAL.includes(type) || DESTRUCTIVE_APPROVAL_TYPES.includes(type) || Boolean(content?.action)
}

/** The part of a decision body naming the version read; nothing for a backend that sends none. */
export function versionBody(version: string | null | undefined): { content_version?: string } {
  return version ? { content_version: version } : {}
}

/** Read a failed decision. The refusals told apart here answer 409 with an object `detail`. */
export function readDecisionFailure<T extends { status: string }>(err: unknown): DecisionFailure<T> {
  if (!isHttpError(err) || err.status !== 409) return { outcome: 'failed' }
  const detail = err.details?.detail as { message?: unknown; approval?: T; blocked_reason?: unknown } | string | null | undefined
  if (typeof detail !== 'object' || detail === null) return { outcome: 'failed' }
  if (typeof detail.blocked_reason === 'string') return { outcome: 'blocked', reason: detail.blocked_reason }
  if (typeof detail.message !== 'string') return { outcome: 'failed' }
  if (!detail.approval) return { outcome: 'reload' }
  return detail.approval.status === 'pending' ? { outcome: 'changed', current: detail.approval } : { outcome: 'settled' }
}
