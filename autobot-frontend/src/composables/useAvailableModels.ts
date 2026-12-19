// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useAvailableModels — dynamic LLM model list from the live system (#3280).
 *
 * Fetches GET /api/models/available which returns models from all configured
 * providers (Ollama, OpenAI, Anthropic, vLLM) with provider, context_window,
 * and capabilities metadata. Results are cached server-side for 60 seconds.
 */

import { ref, computed } from 'vue'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { useLoadingState } from './useLoadingState'

const logger = createLogger('useAvailableModels')

// ===== Type Definitions =====

export interface AvailableModel {
  name: string
  provider: string
  available: boolean
  context_window: number
  capabilities: string[]
}

export interface AvailableModelsResult {
  models: AvailableModel[]
  total_count: number
  providers_queried: string[]
  providers_errored: string[]
  cached: boolean
}

// ===== Composable =====

export function useAvailableModels() {
  const models = ref<AvailableModel[]>([])
  const providersQueried = ref<string[]>([])
  const providersErrored = ref<string[]>([])
  const { isLoading, wrap } = useLoadingState()
  const error = ref<string | null>(null)
  /** True once the first fetch has settled (success or failure); false before it starts. */
  const hasFetched = ref(false)

  const modelNames = computed(() => models.value.map((m) => m.name))

  const availableModelNames = computed(() =>
    models.value.filter((m) => m.available).map((m) => m.name),
  )

  const hasErrors = computed(() => providersErrored.value.length > 0)

  /** The fetch in flight, shared by concurrent callers so a retry never races an older response (#23175). */
  let inFlight: Promise<void> | null = null

  /** Fetch the list; a call while one is in flight joins it. `error` holds until a fetch settles (#23175). */
  function fetchModels(): Promise<void> {
    inFlight ??= wrap(loadModels).finally(() => {
      inFlight = null
    })
    return inFlight
  }

  async function loadModels(): Promise<void> {
    try {
      // The route declares DataResponse[ModelsAvailableData] but replies with the bare list (JSONResponse in
      // api/models.py), and `call` does not unwrap `data`, so the reply is read as AvailableModelsResult. The cast goes
      // when the route's wire shape matches its contract (#23399).
      const data = (await apiClient.call('get', '/api/models/available')) as unknown as AvailableModelsResult
      models.value = data.models ?? []
      providersQueried.value = data.providers_queried ?? []
      providersErrored.value = data.providers_errored ?? []
      error.value = null
      logger.debug('Fetched %d models from providers: %s', models.value.length, data.providers_queried?.join(', '))
      if (data.providers_errored?.length) {
        logger.warn('Providers with errors: %s', data.providers_errored.join(', '))
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : String(err)
      error.value = msg
      logger.error('Failed to fetch available models: %s', msg)
    } finally {
      hasFetched.value = true
    }
  }

  return {
    models,
    modelNames,
    availableModelNames,
    providersQueried,
    providersErrored,
    isLoading,
    error,
    hasFetched,
    hasErrors,
    fetchModels,
  }
}
