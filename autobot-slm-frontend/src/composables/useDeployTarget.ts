// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The target of a new deployment when a node is registered from its dialog (#21629). */
import { watch, type Ref } from 'vue'
import { createLogger } from '@autobot/ui'
import { useFleetStore } from '@/stores/fleet'
import type { SLMNode } from '@/types/slm'

const logger = createLogger('useDeployTarget')

export function useDeployTarget(open: Ref<boolean>, form: Ref<{ node_id: string }>) {
  const fleetStore = useFleetStore()
  // Counts the dialog opening or closing and the target changing.
  let changes = 0
  watch([open, () => form.value.node_id], () => changes++)

  /** Select the new node, unless a target was chosen or the dialog closed during the refresh. */
  async function handleNodeAdded(node: unknown): Promise<void> {
    const added = node as SLMNode
    const before = changes
    await fleetStore.fetchNodes().catch((err) => logger.warn('Failed to refresh nodes:', err))
    // A refresh that failed or does not list it yet must not leave the node out of the list.
    if (!fleetStore.getNode(added.node_id)) fleetStore.setNodeLocal(added)
    if (open.value && before === changes) form.value.node_id = added.node_id
  }

  return { handleNodeAdded }
}
