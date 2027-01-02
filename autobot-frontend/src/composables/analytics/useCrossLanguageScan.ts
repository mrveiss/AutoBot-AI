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
 * `forbidden`: this user may not read it.
 * `stopped`: nobody is waiting any more (page left, or another source).
 */
export type CrossLanguageScanOutcome = 'completed' | 'failed' | 'timedOut' | 'forbidden' | 'lost' | 'stopped'

interface StatusRaw {
  status: 'running' | 'completed' | 'failed' | 'unknown'
  reason?: 'timeout' | null
}

/** One status read: the outcome, `running`, or null when the status could not be read. */
async function readTaskStatus(
  taskId: string,
  withSourceId: (url: string) => string,
): Promise<CrossLanguageScanOutcome | 'running' | null> {
  let refusal = 0
  const endpoint = useFetchEndpoint<StatusRaw, StatusRaw>(
    {
      path: `/api/analytics/codebase/cross-language/status/${encodeURIComponent(taskId)}`,
      scopeToSource: true,
      requireSource: true,
      pickData: (raw) => raw,
      onResponse: (response) => { refusal = response.status; return undefined },
      label: 'Cross-language status',
    },
    { withSourceId },
  )
  await endpoint.load()
  if (refusal === 403) return 'forbidden' // asking again changes nothing
  if (refusal === 404) return 'lost'
  const raw = endpoint.data.value
  if (!raw?.status) return null
  if (raw.status === 'failed' && raw.reason === 'timeout') return 'timedOut'
  return raw.status === 'unknown' ? 'lost' : raw.status
}

/** Longer waits between unreadable reads, and `lost` once the outage has lasted too long. */
function unreadBackoff() {
  let misses = 0
  let since = 0
  let nextReadAt = 0
  return {
    waiting: (): boolean => Date.now() < nextReadAt,
    reset: (): void => { misses = 0; nextReadAt = 0 },
    miss: (): 'lost' | null => {
      const now = Date.now()
      if (misses === 0) since = now
      if (now - since >= MAX_UNREAD_MS) return 'lost'
      nextReadAt = now + Math.min(POLL_INTERVAL_MS * 2 ** misses, MAX_RETRY_WAIT_MS)
      misses += 1
      return null
    },
  }
}

/** The one task being waited for, and the promise that its outcome settles. */
function waitedTask() {
  let current: { taskId: string; done: Promise<CrossLanguageScanOutcome> } | null = null
  let settle: ((outcome: CrossLanguageScanOutcome) => void) | null = null
  return {
    doneOf: (taskId: string) => (current?.taskId === taskId ? current.done : null),
    finish: (outcome: CrossLanguageScanOutcome): void => {
      settle?.(outcome)
      settle = null
      current = null
    },
    begin: (taskId: string): Promise<CrossLanguageScanOutcome> => {
      const done = new Promise<CrossLanguageScanOutcome>((resolve) => { settle = resolve })
      current = { taskId, done }
      return done
    },
  }
}

export function useCrossLanguageScan(withSourceId: (url: string) => string) {
  let scope = ''
  const backoff = unreadBackoff()
  const waited = waitedTask()

  const readStatus = async (taskId: string): Promise<CrossLanguageScanOutcome | null> => {
    if (withSourceId(CROSS_LANGUAGE_PATH) !== scope) return 'stopped'
    if (backoff.waiting()) return null
    const status = await readTaskStatus(taskId, withSourceId)
    if (status === null) return backoff.miss()
    backoff.reset()
    return status === 'running' ? null : status
  }

  // No attempt limit: the server ends every task as completed, failed or unknown.
  const poller = usePollingJob<CrossLanguageScanOutcome | null>(readStatus, {
    intervalMs: POLL_INTERVAL_MS,
    maxAttempts: Number.MAX_SAFE_INTEGER,
    isComplete: (outcome) => outcome !== null,
    onDone: (outcome) => waited.finish(outcome as CrossLanguageScanOutcome),
  })

  const follow = (taskId: string): Promise<CrossLanguageScanOutcome> => {
    const running = waited.doneOf(taskId)
    if (running) return running
    waited.finish('stopped')
    scope = withSourceId(CROSS_LANGUAGE_PATH)
    backoff.reset()
    const done = waited.begin(taskId)
    poller.start(taskId)
    return done
  }

  if (getCurrentScope()) onScopeDispose(() => waited.finish('stopped'))

  return { follow }
}
