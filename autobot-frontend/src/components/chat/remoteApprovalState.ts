// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Types and error mapping for the per-session Slack remote approval setting (#23307). */
import { isHttpError } from '@autobot/ui'
import { formatDate } from '@/utils/formatHelpers'
import type { components } from '@/types/generated/api'

export type RemoteApprovalState = components['schemas']['RemoteApprovalData']

/** A stored secret the user may pick; only the id and display name are used, never a value. */
export interface OwnSecret {
  id: string
  name: string
  created_at?: string | null
}

const SHORT_ID_LENGTH = 8

/**
 * The picker text. The server lists only Slack user-token entries, which share a stored name, so each label carries
 * the date added and a short id: two tokens added on the same day still read differently.
 */
export function accountLabel(secret: OwnSecret, slackLabel: (date: string, id: string) => string): string {
  const id = secret.id.slice(0, SHORT_ID_LENGTH)
  return slackLabel(secret.created_at ? formatDate(secret.created_at) : '', id)
}

const HTTP_CONFLICT = 409
const HTTP_UNAVAILABLE = 503

export function emptyRemoteApproval(sessionId: string): RemoteApprovalState {
  return { session_id: sessionId, registered: false, unverified: false, revoked: false } as RemoteApprovalState
}

/** The i18n key for a failed call: 409 the secret cannot be used, 503 Slack unreachable, else a generic failure. */
export function remoteApprovalErrorKey(err: unknown): string {
  const status = isHttpError(err) ? err.status : 0
  if (status === HTTP_CONFLICT) return 'chat.settings.remoteApproval.errorUnusable'
  if (status === HTTP_UNAVAILABLE) return 'chat.settings.remoteApproval.errorUnavailable'
  return 'chat.settings.remoteApproval.errorGeneric'
}
