// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { isHttpError } from '@autobot/ui'

const GATEWAY_TIMEOUT = 504

/** No answer came (a timeout, a lost connection), so the server may still be at work or already done. */
export function isUnanswered(err: unknown): boolean {
  return !isHttpError(err) || err.status === GATEWAY_TIMEOUT
}
