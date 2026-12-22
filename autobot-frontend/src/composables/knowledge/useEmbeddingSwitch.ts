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

import { computed, onMounted, ref, watch, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { httpErrorFrom } from '@autobot/ui'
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

/** States in which the switch has cut over to the new model, so the model list is now stale. */
export const SUCCESS_SWITCH_STATES = ['completed', 'completed_with_warnings'] as const

const POLL_INTERVAL_MS = 3000

type StatusRef = Ref<EmbeddingSwitchData | null>

type PollErrorRef = Ref<string>

/** Bumped whenever a response or a stop supersedes any status GET still in flight. */
type Generation = { value: number }

/** The one place a fresh status lands: any successful fetch also clears the stale poll warning. */
function applyStatus(
  status: StatusRef,
  pollError: PollErrorRef,
  data: EmbeddingSwitchData | null | undefined,
): void {
  status.value = data ?? null
  pollError.value = ''
}

/** A GET that began before a newer response (cancel/start) or a stop is dropped, not applied. */
async function fetchStatus(
  status: StatusRef,
  pollError: PollErrorRef,
  gen: Generation,
): Promise<void> {
  const seen = gen.value
  const res = await apiClient.call('get', '/api/embeddings/switch/status')
  if (gen.value !== seen) return
  applyStatus(status, pollError, res.data)
}

async function fetchModels(
  models: Ref<EmbeddingModelOption[]>,
  activeModel: Ref<string>,
): Promise<void> {
  const res = await apiClient.call('get', '/api/embeddings/models')
  models.value = res.data?.models ?? []
  activeModel.value = res.data?.active ?? ''
}

/** Runs `action` under `busy`; a failure shows its backend detail, else the translated `fallback` (#23023). */
async function guarded(
  busy: Ref<boolean>,
  error: Ref<string>,
  fallback: string,
  action: () => Promise<void>,
): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (err) {
    error.value = extractApiErrorMessage(err, fallback)
  } finally {
    busy.value = false
  }
}

function createActions(
  status: StatusRef,
  pollError: PollErrorRef,
  busy: Ref<boolean>,
  error: Ref<string>,
  gen: Generation,
  fallback: string,
) {
  const startSwitch = (model: string) =>
    guarded(busy, error, fallback, async () => {
      // The start replies 202, which the typed `call` does not read (JSON 200/201/204 only): callRaw + parse.
      const res = await apiClient.callRaw('post', '/api/embeddings/switch', { body: { model } })
      if (!res.ok) throw await httpErrorFrom(res)
      const payload = (await res.json()) as { data?: EmbeddingSwitchData | null }
      gen.value++
      applyStatus(status, pollError, payload.data)
    })
  const cancelSwitch = () =>
    guarded(busy, error, fallback, async () => {
      const res = await apiClient.call('delete', '/api/embeddings/switch')
      gen.value++
      applyStatus(status, pollError, res.data)
    })
  return { startSwitch, cancelSwitch }
}

/** Poll the status; a failure sets `pollError` and is rethrown so the poller still backs off. */
function createPollFn(
  status: StatusRef,
  pollError: PollErrorRef,
  gen: Generation,
  failureMessage: string,
) {
  return async (): Promise<void> => {
    try {
      await fetchStatus(status, pollError, gen)
    } catch (err) {
      pollError.value = failureMessage
      throw err
    }
  }
}

function createDerived(status: StatusRef) {
  const state = computed(() => status.value?.state ?? 'idle')
  const isActive = computed(() => (ACTIVE_SWITCH_STATES as readonly string[]).includes(state.value))
  const isRunning = computed(() =>
    (RUNNING_SWITCH_STATES as readonly string[]).includes(state.value),
  )
  const percent = computed(() => {
    const total = status.value?.total ?? 0
    return total > 0 ? Math.round(((status.value?.done ?? 0) / total) * 100) : 0
  })
  return { state, isActive, isRunning, percent }
}

/** Poll while active; on stop drop in-flight GETs; on a successful cut-over refresh the model list. */
function watchSwitch(
  derived: ReturnType<typeof createDerived>,
  poller: { start: () => void; stop: () => void },
  pollError: PollErrorRef,
  gen: Generation,
  refreshModels: () => Promise<void>,
) {
  watch(derived.isActive, (active) => {
    if (active) return poller.start()
    gen.value++
    poller.stop()
    pollError.value = ''
  })
  watch(derived.state, (next, prev) => {
    const wasActive = (ACTIVE_SWITCH_STATES as readonly string[]).includes(prev)
    if (wasActive && (SUCCESS_SWITCH_STATES as readonly string[]).includes(next)) refreshModels()
  })
}

export function useEmbeddingSwitch() {
  const { t } = useI18n()
  const status: StatusRef = ref(null)
  const models = ref<EmbeddingModelOption[]>([])
  const activeModel = ref('')
  const error = ref('')
  const pollError = ref('')
  const busy = ref(false)
  const derived = createDerived(status)
  const gen: Generation = { value: 0 }
  const poll = createPollFn(status, pollError, gen, t('knowledge.embeddingSwitch.pollFailed'))
  const poller = useBackoffPoller({ fn: poll, baseInterval: POLL_INTERVAL_MS })
  const failed = t('knowledge.embeddingSwitch.actionFailed')
  const refreshModels = () => guarded(busy, error, failed, () => fetchModels(models, activeModel))
  watchSwitch(derived, poller, pollError, gen, refreshModels)
  const load = () =>
    guarded(busy, error, failed, async () => {
      await Promise.all([fetchStatus(status, pollError, gen), fetchModels(models, activeModel)])
    })
  onMounted(load)
  const actions = createActions(status, pollError, busy, error, gen, failed)
  return { status, models, activeModel, error, pollError, busy, ...derived, ...actions, load }
}
