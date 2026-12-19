// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** Types and error mapping for the per-session Slack remote approval setting (#23307). */
import { isHttpError } from '@autobot/ui'
import type { components } from '@/types/generated/api'

export type RemoteApprovalState = components['schemas']['RemoteApprovalData']

/** A stored secret the user may pick; only the id and display name are used, never a value. */
export interface OwnSecret {
  id: string
  name: string
  created_at?: string | null
}

/** Stored name of a bridged Slack token: the connector's own name, identical for every token, so the date tells them apart. */
const SLACK_BRIDGED_NAME_PREFIX = 'connector:slack:'

/** The picker text: a stored Slack token is labelled by when it was added (its stored name says nothing), others by name. */
export function accountLabel(secret: OwnSecret, slackLabel: (date: string) => string): string {
  if (!secret.name.startsWith(SLACK_BRIDGED_NAME_PREFIX)) return secret.name
  return slackLabel(secret.created_at ? secret.created_at.slice(0, 10) : secret.id.slice(0, 8))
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
