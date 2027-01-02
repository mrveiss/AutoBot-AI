// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** How long the page waits for a background analysis, and what it says when it stops (#20491). */

import i18n from '@/i18n'

export const POLL_INTERVAL_MS = 2000
/** Above the longest run the server allows. */
export const TASK_WAIT_MAX_MS = 60 * 60_000
/** How long a task may stay unseen: not taken up yet, or gone (expired, lost). */
export const TASK_PICKUP_MAX_MS = 10 * 60_000

/** The `usePollingJob` options of a task poller; `onStopped` gets the sentence to show. */
export const taskWaitOptions = (onStopped: (message: string) => void) => ({
  intervalMs: POLL_INTERVAL_MS,
  maxAttempts: TASK_WAIT_MAX_MS / POLL_INTERVAL_MS,
  onExhausted: () => onStopped(i18n.global.t('analytics.codebase.stoppedWaiting', { minutes: TASK_WAIT_MAX_MS / 60_000 })),
})

/**
 * The limit on an unbroken wait for a task to be taken up (#20491). Call it once per status answer
 * with whether the task was still unseen; `true` means the page stops waiting, and `stop` has run with
 * the sentence to show, unless `silent()` says nobody asked: a run only followed, which no start joined.
 */
export function pickupLimit(silent: () => boolean, stop: (message: string | null) => void) {
  let unbroken = 0
  return (unseen: boolean): boolean => {
    unbroken = unseen ? unbroken + 1 : 0
    if (unbroken <= TASK_PICKUP_MAX_MS / POLL_INTERVAL_MS) return false
    const minutes = TASK_PICKUP_MAX_MS / 60_000
    stop(silent() ? null : i18n.global.t('analytics.codebase.notTakenUp', { minutes }))
    return true
  }
}
