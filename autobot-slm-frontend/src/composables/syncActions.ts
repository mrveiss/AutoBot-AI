// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * What the last sync left undone (#23661, #23756): the recorded actions of a role sync, or the warnings of a
 * single-node sync. Shared so a failed optional step can be shown wherever the sync was started from.
 */
import { ref } from 'vue'

import type { components } from '@/types/generated/api'

export type SyncAction = components['schemas']['PostSyncActionRunResponse']

export const lastSyncActions = ref<SyncAction[]>([])
export const lastSyncWarnings = ref<string[]>([])

export function clearSyncRecord(): void {
  lastSyncActions.value = []
  lastSyncWarnings.value = []
}

/** Remember what a sync response recorded, and hand the response on. One without a record clears nothing. */
export function noteSyncActions<T extends object>(response: T): T {
  const { actions, warnings } = response as { actions?: SyncAction[]; warnings?: string[] }
  if (actions || warnings) {
    lastSyncActions.value = actions ?? []
    lastSyncWarnings.value = warnings ?? []
  }
  return response
}
