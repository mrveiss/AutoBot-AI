// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Rebuild the code graph of the selected source (#21366).
 *
 * `POST /api/knowledge_base/index/code` queues the build (the one trigger that writes the graph the impact
 * walk and the developer tools read) and answers at once with a `task_id`; the build runs in the background.
 * `GET /api/knowledge_base/index/code/status/{task_id}` reports it, and `usePollingJob` polls until the task
 * is `completed` or `failed`. The route requires the code source (#21010): `withSourceId` supplies it.
 */

import { computed, ref, watch } from 'vue'

import i18n from '@/i18n'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { sourceIdInUrl } from '@/utils/sourceIdInUrl'
import { usePollingJob } from '@/composables/usePollingJob'

const logger = createLogger('useCodeGraphRebuild')

/** Poll interval, and the longest wait (`MAX_POLLS * POLL_INTERVAL_MS`) before the page stops watching. */
export const POLL_INTERVAL_MS = 2000
export const MAX_POLLS = 900
/** Consecutive failed polls after which the status is reported lost rather than retried forever. */
export const POLL_ERROR_LIMIT = 5

export type RebuildPhase = 'idle' | 'running' | 'done' | 'failed'

export interface IndexTaskStatus {
  task_id: string
  status: string
  message?: string | null
  progress_percent?: number | null
  error?: string | null
}

export interface UseCodeGraphRebuildOptions {
  /** Appends the selected code source to a URL; the route requires `source_id` (#21010). */
  withSourceId: (url: string) => string
}

const isTerminal = (s: IndexTaskStatus): boolean => s.status === 'completed' || s.status === 'failed'

export function useCodeGraphRebuild({ withSourceId }: UseCodeGraphRebuildOptions) {
  const phase = ref<RebuildPhase>('idle')
  const errorMessage = ref<string | null>(null)

  const t = (key: string): string => i18n.global.t(key)

  function finish(status: IndexTaskStatus): void {
    if (status.status === 'completed') {
      phase.value = 'done'
      logger.info('Code graph rebuild %s completed', status.task_id)
      return
    }
    phase.value = 'failed'
    errorMessage.value = status.error || status.message || t('analytics.codebase.rebuildGraph.failed')
    logger.error('Code graph rebuild %s failed: %s', status.task_id, errorMessage.value)
  }

  const poller = usePollingJob<IndexTaskStatus>(
    (taskId) =>
      apiClient.call('get', '/api/knowledge_base/index/code/status/{task_id}', {
        path: { task_id: taskId },
      }) as Promise<IndexTaskStatus>,
    {
      intervalMs: POLL_INTERVAL_MS,
      maxAttempts: MAX_POLLS,
      consecutiveErrorLimit: POLL_ERROR_LIMIT,
      isComplete: isTerminal,
      onDone: finish,
    },
  )

  // Polling that stopped while the task never reported an end (the wait ran out, or the status route kept
  // failing) is neither done nor running: say it was lost instead of showing a progress bar that never moves.
  watch(poller.isPolling, (polling) => {
    if (polling || phase.value !== 'running') return
    phase.value = 'failed'
    errorMessage.value = t('analytics.codebase.rebuildGraph.statusLost')
  })

  const progressPercent = computed(() => Math.max(0, Math.min(100, poller.data.value?.progress_percent ?? 0)))
  const progressMessage = computed(() => poller.data.value?.message ?? '')

  async function rebuild(force = false): Promise<void> {
    if (phase.value === 'running') return
    const sourceId = sourceIdInUrl(withSourceId('/'))
    errorMessage.value = null
    if (!sourceId) {
      phase.value = 'failed'
      errorMessage.value = t('analytics.codebase.impact.needsSource')
      return
    }
    phase.value = 'running'
    try {
      const queued = (await apiClient.call('post', '/api/knowledge_base/index/code', {
        body: { source_id: sourceId, force },
      })) as { task_id?: string }
      if (!queued.task_id) throw new Error('index/code answered without a task_id')
      logger.info('Code graph rebuild queued for source %s as %s', sourceId, queued.task_id)
      poller.start(queued.task_id)
    } catch (err) {
      phase.value = 'failed'
      errorMessage.value = t('analytics.codebase.rebuildGraph.startFailed')
      logger.error('Could not queue the code graph rebuild:', err)
    }
  }

  return { phase, errorMessage, progressPercent, progressMessage, rebuild }
}
