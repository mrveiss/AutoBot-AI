// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** How long the page waits for a background analysis, and what it says when it stops (#20491). */

import i18n from '@/i18n'

export const POLL_INTERVAL_MS = 2000
/** Above the longest run the server allows. */
export const TASK_WAIT_MAX_MS = 60 * 60_000

/** The `usePollingJob` options of a task poller; `onStopped` gets the sentence to show. */
export const taskWaitOptions = (onStopped: (message: string) => void) => ({
  intervalMs: POLL_INTERVAL_MS,
  maxAttempts: TASK_WAIT_MAX_MS / POLL_INTERVAL_MS,
  onExhausted: () => onStopped(i18n.global.t('analytics.codebase.stoppedWaiting', { minutes: TASK_WAIT_MAX_MS / 60_000 })),
})
