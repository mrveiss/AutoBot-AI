// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What the parts of the fleet store share (#21849): the error state, and which read may still write.
 *
 * The contract of every action: one that fails records why and throws the request's error, so a
 * failure never reads as "nothing there"; one whose change succeeded resolves even when the read
 * after it fails, and that read's failure is recorded apart, in `refreshError`.
 */

import type { Ref } from 'vue'
import { httpErrorText, isHttpError, useLatestRequest } from '@autobot/ui'
import type { useSlmApi } from '@/composables/useSlmApi'
import type { SLMNode } from '@/types/slm'
import i18n from '@/i18n'
import { errorText } from '@/utils/errorText'

/** The text of a failed request: the server's own reason first, else the translated fallback. */
export function failureText(err: unknown, fallback: string): string {
  return isHttpError(err) ? httpErrorText(err, fallback) : errorText(err, fallback)
}

/**
 * Only the newest read of a kind, per node, may write the store. A newer read, `drop` (the node
 * was removed or its cache cleared) and `dropAll` (reset) take that right from those under way.
 */
export function createReadGuard() {
  const requests = new Map<string, Map<string, ReturnType<typeof useLatestRequest>>>()

  /** Claim the read of `kind`; the returned test says whether it may still write. */
  function claim(kind: string, nodeId = ''): () => boolean {
    const ofNode = requests.get(nodeId) ?? new Map()
    requests.set(nodeId, ofNode)
    const latest = ofNode.get(kind) ?? useLatestRequest()
    ofNode.set(kind, latest)
    const token = latest.begin()
    return () => latest.isCurrent(token)
  }

  let resets = 0

  const drop = (nodeId: string): void => requests.get(nodeId)?.forEach((latest) => latest.invalidate())
  const dropAll = (): void => {
    resets += 1
    requests.forEach((_, nodeId) => drop(nodeId))
  }
  /** Taken before a request; the returned test says whether no reset (a sign-out) came since. */
  function sinceReset(): () => boolean {
    const at = resets
    return () => at === resets
  }
  /** Every read about one node; the fleet-wide ones ('' as node) go on. */
  const dropNodes = (): void => requests.forEach((_, nodeId) => nodeId && drop(nodeId))

  return { claim, drop, dropAll, dropNodes, sinceReset }
}

export interface FleetContext {
  api: ReturnType<typeof useSlmApi>
  nodes: Ref<Map<string, SLMNode>>
  selectedNode: Ref<SLMNode | null>
  error: Ref<string | null>
  /** Set when a change succeeded but what it changed could not be read again. */
  refreshError: Ref<string | null>
  reads: ReturnType<typeof createReadGuard>
}

/** Record why an action failed; `fallbackKey` is the text used when the server gave no reason. */
export function reportError(ctx: FleetContext, err: unknown, fallbackKey: string): void {
  ctx.error.value = failureText(err, i18n.global.t(fallbackKey))
}

/** Run one request, recording its failure and passing it on. */
export async function recorded<T>(ctx: FleetContext, fallbackKey: string, request: () => Promise<T>): Promise<T> {
  const held = ctx.reads.sinceReset()
  try {
    return await request()
  } catch (err) {
    if (held()) reportError(ctx, err, fallbackKey)
    throw err
  }
}

/**
 * The reads that follow a change that succeeded: a failure here does not undo the change. `held`
 * was taken before the change (`reads.sinceReset`): after a reset nothing is read or recorded.
 */
export async function refreshAfter(
  ctx: FleetContext,
  held: () => boolean,
  ...reads: Array<() => Promise<unknown>>
): Promise<void> {
  for (const read of reads) {
    if (!held()) return
    try {
      await read()
    } catch (err) {
      if (!held()) return
      const reason = failureText(err, i18n.global.t('common.errors.unknown'))
      ctx.refreshError.value = i18n.global.t('fleet.errors.doneNotRefreshed', { reason })
    }
  }
}

/** Store a node, keeping the selection on the same entry. */
export function storeNode(ctx: FleetContext, node: SLMNode): void {
  ctx.nodes.value.set(node.node_id, node)
  if (ctx.selectedNode.value?.node_id === node.node_id) ctx.selectedNode.value = node
}
