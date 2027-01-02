// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Composable: useCrossLanguageScan (#22612)
 *
 * Follows a cross-language analysis task until it ends. The analysis is a
 * background task: the POST only names it, and its status route says whether
 * it is running, completed, failed or unknown.
 */

import { onScopeDispose, getCurrentScope } from 'vue'
import { useFetchEndpoint } from '@/composables/api/useFetchEndpoint'
import { usePollingJob } from '@/composables/usePollingJob'

const CROSS_LANGUAGE_PATH = '/api/analytics/codebase/cross-language'

const POLL_INTERVAL_MS = 2000
/** How long the status may stay unreadable (a restart, a network gap) before following ends. */
const MAX_UNREAD_MS = 5 * 60_000
/** The wait between unreadable reads doubles from the poll interval up to this. */
const MAX_RETRY_WAIT_MS = 30_000

/**
 * `lost`: the task's state is not known: the server does not know it, or its status cannot be read.
 * `stopped`: nobody is waiting any more (page left, or another source).
 */
export type CrossLanguageScanOutcome = 'completed' | 'failed' | 'timedOut' | 'lost' | 'stopped'

interface StatusRaw {
  status: 'running' | 'completed' | 'failed' | 'unknown'
  reason?: 'timeout' | null
}

export function useCrossLanguageScan(withSourceId: (url: string) => string) {
  let scope = ''
  let unread = 0
  let unreadSince = 0
  let nextReadAt = 0
  let current: { taskId: string; done: Promise<CrossLanguageScanOutcome> } | null = null
  let settle: ((outcome: CrossLanguageScanOutcome) => void) | null = null

  const finish = (outcome: CrossLanguageScanOutcome) => {
    settle?.(outcome)
    settle = null
    current = null
  }

  /** Wait longer after each unreadable read; `lost` once the outage has lasted too long. */
  const afterUnreadRead = (): 'lost' | null => {
    const now = Date.now()
    if (unread === 0) unreadSince = now
    if (now - unreadSince >= MAX_UNREAD_MS) return 'lost'
    nextReadAt = now + Math.min(POLL_INTERVAL_MS * 2 ** unread, MAX_RETRY_WAIT_MS)
    unread += 1
    return null
  }

  const readStatus = async (taskId: string): Promise<CrossLanguageScanOutcome | null> => {
    if (withSourceId(CROSS_LANGUAGE_PATH) !== scope) return 'stopped'
    if (Date.now() < nextReadAt) return null
    const endpoint = useFetchEndpoint<StatusRaw, StatusRaw>(
      {
        path: `/api/analytics/codebase/cross-language/status/${encodeURIComponent(taskId)}`,
        scopeToSource: true,
        requireSource: true,
        pickData: (raw) => raw,
        label: 'Cross-language status',
      },
      { withSourceId },
    )
    await endpoint.load()
    const status = endpoint.data.value?.status
    if (!status) return afterUnreadRead()
    unread = 0
    if (status === 'running') return null
    if (status === 'failed' && endpoint.data.value?.reason === 'timeout') return 'timedOut'
    return status === 'unknown' ? 'lost' : status
  }

  // No attempt limit: the server ends every task as completed, failed or unknown.
  const poller = usePollingJob<CrossLanguageScanOutcome | null>(readStatus, {
    intervalMs: POLL_INTERVAL_MS,
    maxAttempts: Number.MAX_SAFE_INTEGER,
    isComplete: (outcome) => outcome !== null,
    onDone: (outcome) => finish(outcome as CrossLanguageScanOutcome),
  })

  const follow = (taskId: string): Promise<CrossLanguageScanOutcome> => {
    if (current?.taskId === taskId) return current.done
    finish('stopped')
    scope = withSourceId(CROSS_LANGUAGE_PATH)
    unread = 0
    nextReadAt = 0
    const done = new Promise<CrossLanguageScanOutcome>((resolve) => {
      settle = resolve
    })
    current = { taskId, done }
    poller.start(taskId)
    return done
  }

  if (getCurrentScope()) onScopeDispose(() => finish('stopped'))

  return { follow }
}
