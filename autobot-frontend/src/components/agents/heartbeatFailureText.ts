// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { httpErrorText, isHttpError, ownValue } from '@autobot/ui'

const FAILURE_KEYS: Record<number, string> = {
  403: 'forbidden',
  404: 'notFound',
  409: 'conflict',
  422: 'invalid',
}

/** What the user reads for a failed heartbeat call: the server's own `detail`, else a message keyed by the status. */
export function heartbeatFailureText(err: unknown, t: (key: string) => string): string {
  const status = isHttpError(err) ? err.status : 0
  const key = ownValue(FAILURE_KEYS, status, 'generic')
  const fallback = t(`agent.heartbeatErrors.${key}`)
  // A FastAPI 422 sends `detail` as an array of validation errors; that is not text to show a user.
  if (isHttpError(err) && typeof err.details?.detail !== 'string' && err.details?.detail != null) return fallback
  return httpErrorText(err, fallback)
}
