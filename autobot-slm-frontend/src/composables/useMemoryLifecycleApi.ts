// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Memory lifecycle API (#12632): which facts are used, which are not, and which ones
 * qualify for deletion, per node. Read only: `GET /api/memory/lifecycle` on the SLM backend, which asks each node.
 *
 * The shapes and the causes are the generated contract's. `CAUSE_KEYS` must name every cause the
 * backend can give: a cause added there is a type error here until it has a text (#14888).
 */

import { slmApiClient } from '@/utils/ApiClient'
import type { components } from '@/types/generated/api'
import { ownValue } from '@autobot/ui'

type Schemas = components['schemas']
export type MemoryLifecycle = Schemas['MemoryLifecycleResponse']
export type NodeMemoryLifecycle = Schemas['NodeMemoryLifecycle']
export type LifecycleFactUsage = Schemas['LifecycleFactUsage']
export type NodeReadFailure = Schemas['NodeReadFailure']

/** Cause -> its key under `monitoring.memoryLifecycle.causes`. */
export const CAUSE_KEYS: Record<NodeReadFailure, string> = {
  node_unreachable: 'unreachable',
  node_timeout: 'timeout',
  node_url_not_configured: 'urlNotConfigured',
  internal_api_key_not_configured: 'keyNotConfigured', // pragma: allowlist secret
  service_signing_key_missing: 'signingKeyMissing',
  node_status: 'httpStatus',
  node_bad_payload: 'badPayload',
}

/** Answers of a node whose meaning is known; any other one is shown with its number. */
export const HTTP_STATUS_KEYS: Readonly<Record<number, string>> = { 401: 'refused', 404: 'tooOld' }

/** Where the text for a node's failure is, below `monitoring.memoryLifecycle.causes`. */
export function causeKey(node: Pick<NodeMemoryLifecycle, 'error' | 'http_status'>): string | null {
  if (!node.error) return null
  if (node.error === 'node_status' && node.http_status != null) return ownValue(HTTP_STATUS_KEYS, node.http_status, CAUSE_KEYS.node_status)
  return ownValue(CAUSE_KEYS, node.error, null)
}

export function useMemoryLifecycleApi() {
  function getLifecycle(): Promise<MemoryLifecycle> {
    return slmApiClient.getContract('/api/memory/lifecycle')
  }

  return { getLifecycle }
}
