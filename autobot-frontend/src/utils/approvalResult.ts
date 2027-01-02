// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The answer to an approve/deny request is HTTP 200 even when it was refused, so
 * the body's `status` decides (#20674, #21174). `status: "error"` means the
 * approval is still pending: never report it as done.
 */

/** The backend's refusal when Redis cannot confirm the approval's state. */
export const APPROVAL_STATE_UNAVAILABLE = 'Approval state unavailable, retry'

/** The refusal body for an approval that is not pending; the server now answers it with HTTP 409 (#19951). */
export const NO_PENDING_APPROVAL = 'No pending approval'

/** True when *err* is the 409 the server answers a second decision on a decided approval with (#19951). */
export function isAlreadyDecided(err: unknown): boolean {
  return typeof err === 'object' && err !== null && (err as { status?: unknown }).status === 409
}

export interface ApprovalResponseBody {
  status?: string
  error?: string
  [key: string]: unknown
}

/** The message to show for a refused approval answer, or `null` if the body is not an error. */
export function approvalErrorMessage(
  body: ApprovalResponseBody | null | undefined,
  t: (key: string) => string
): string | null {
  if (!body || body.status !== 'error') return null
  if (body.error === APPROVAL_STATE_UNAVAILABLE) return t('ui.commandPermission.approvalStateUnavailable')
  return body.error ?? t('ui.commandPermission.executionFailed')
}

export interface DenialAnswer {
  pending: boolean
  message: string
  type: 'info' | 'success' | 'error'
}

/** What the answer to a denial means: what to tell the person, and whether the command still waits. */
export async function readDenialAnswer(response: Response, t: (key: string) => string): Promise<DenialAnswer> {
  // 409: already decided (#19951)
  if (response.status === 409) return { pending: false, message: t('chat.interface.alreadyDecided'), type: 'info' }
  if (!response.ok) throw new Error(`Server returned ${response.status}`)
  // 200 can carry a refusal: still pending (#21174)
  const refusal = approvalErrorMessage(await response.json(), t)
  if (refusal) return { pending: true, message: refusal, type: 'error' }
  return { pending: false, message: t('chat.interface.feedbackSent'), type: 'success' }
}
