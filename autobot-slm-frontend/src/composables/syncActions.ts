// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The recorded actions of the last role sync (#23661).
 * Shared so a failed optional step can be shown wherever the sync was started from.
 */
import { ref } from 'vue'

import type { components } from '@/types/generated/api'

export type SyncAction = components['schemas']['PostSyncActionRunResponse']

export const lastSyncActions = ref<SyncAction[]>([])

/** Remember what a sync response recorded, and hand the response on. One without a record clears nothing. */
export function noteSyncActions<T extends object>(response: T): T {
  const { actions } = response as { actions?: SyncAction[] }
  if (actions) lastSyncActions.value = actions
  return response
}
