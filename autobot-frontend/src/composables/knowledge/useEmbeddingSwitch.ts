// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useEmbeddingSwitch Composable (#22461)
 *
 * Status, start and cancel of the knowledge-base embedding-model switch (#19379), plus the
 * model list it can switch to. Every call goes through the typed ApiClient, so the paths are
 * checked against the generated api.ts. Backend refusals (409 "already running", 400 "not an
 * embedding model", the orphaned 409) are surfaced verbatim in `error`.
 */

import { computed, onMounted, ref, watch } from 'vue'
import apiClient from '@/utils/ApiClient'
import { useBackoffPoller } from '@/composables/useBackoffPoller'
import { extractApiErrorMessage } from '@/utils/errorExtract'
import type { components } from '@/types/generated/api'

export type EmbeddingSwitchData = components['schemas']['EmbeddingSwitchData']
export type EmbeddingModelOption = components['schemas']['EmbeddingModelOption']

/** States in which a switch holds the claim and is still moving; the status is polled while in one. */
export const ACTIVE_SWITCH_STATES = ['building', 'settling', 'stale', 'orphaned'] as const
/** States in which a build is running, so a second start is pointless; the backend refuses it with a 409. */
export const RUNNING_SWITCH_STATES = ['building', 'settling'] as const

const POLL_INTERVAL_MS = 3000

export function useEmbeddingSwitch() {
  const status = ref<EmbeddingSwitchData | null>(null)
  const models = ref<EmbeddingModelOption[]>([])
  const activeModel = ref('')
  const error = ref('')
  const busy = ref(false)

  const state = computed(() => status.value?.state ?? 'idle')
  const isActive = computed(() => (ACTIVE_SWITCH_STATES as readonly string[]).includes(state.value))
  const isRunning = computed(() => (RUNNING_SWITCH_STATES as readonly string[]).includes(state.value))
  const percent = computed(() => {
    const total = status.value?.total ?? 0
    return total > 0 ? Math.round(((status.value?.done ?? 0) / total) * 100) : 0
  })

  async function refreshStatus(): Promise<void> {
    const res = await apiClient.call('get', '/api/embeddings/switch/status')
    status.value = res.data ?? null
  }

  async function loadModels(): Promise<void> {
    const res = await apiClient.call('get', '/api/embeddings/models')
    models.value = res.data?.models ?? []
    activeModel.value = res.data?.active ?? ''
  }

  async function guarded(action: () => Promise<void>): Promise<void> {
    busy.value = true
    error.value = ''
    try {
      await action()
    } catch (err) {
      error.value = extractApiErrorMessage(err, '')
    } finally {
      busy.value = false
    }
  }

  const startSwitch = (model: string) =>
    guarded(async () => {
      const res = await apiClient.call('post', '/api/embeddings/switch', { body: { model } })
      status.value = res.data ?? null
    })

  const cancelSwitch = () =>
    guarded(async () => {
      const res = await apiClient.call('delete', '/api/embeddings/switch')
      status.value = res.data ?? null
    })

  const poller = useBackoffPoller({ fn: refreshStatus, baseInterval: POLL_INTERVAL_MS })
  watch(isActive, (active) => (active ? poller.start() : poller.stop()))

  const load = () => guarded(async () => void (await Promise.all([refreshStatus(), loadModels()])))
  onMounted(load)

  return { status, models, activeModel, error, busy, state, isActive, isRunning, percent, startSwitch, cancelSwitch, load }
}
