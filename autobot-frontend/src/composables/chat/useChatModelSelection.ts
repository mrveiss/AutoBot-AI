// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useChatModelSelection — per-request/per-conversation model & provider
 * override for the chat composer (#11585).
 *
 * Wraps useAvailableModels (GET /api/models/available) and holds the user's
 * model choice. The empty string means "auto" — no override is sent and the
 * backend uses its per-conversation/global default. When a model is chosen,
 * its provider is derived from the live model metadata so the backend can
 * validate and pin it via the provider-registry seam.
 *
 * The choice is persisted in localStorage so it survives reloads; the backend
 * additionally pins the provider per conversation once a message is sent.
 */

import { ref, computed, watch } from 'vue'
import { useAvailableModels, type AvailableModel } from '../useAvailableModels'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useChatModelSelection')

const STORAGE_KEY = 'autobot-chat-model-override'

/** '' = auto (no override sent). Module-level so all composer instances agree. */
const selectedModel = ref<string>('')
let _initialized = false

function loadPersistedSelection(): void {
  try {
    selectedModel.value = localStorage.getItem(STORAGE_KEY) ?? ''
  } catch (err) {
    logger.warn('Failed to load persisted model selection:', err)
  }
}

function persistSelection(model: string): void {
  try {
    if (model) {
      localStorage.setItem(STORAGE_KEY, model)
    } else {
      localStorage.removeItem(STORAGE_KEY)
    }
  } catch (err) {
    logger.warn('Failed to persist model selection:', err)
  }
}

export interface ModelOverrideFields {
  model?: string
  provider?: string
}

/** auto: no override · available: live · pending: model list still loading ·
 *  unavailable: loaded (or fetch failed) and the choice is not a live model. */
type SelectionState = 'auto' | 'available' | 'pending' | 'unavailable'

function selectionState(selected: string, liveNames: string[], pending: boolean): SelectionState {
  if (!selected) return 'auto'
  if (liveNames.includes(selected)) return 'available'
  return pending ? 'pending' : 'unavailable'
}

/** Picker options: live models, plus the persisted choice when it is not live —
 *  flagged `available: false` once known unavailable, plain while still loading (#22896). */
function buildPickerModels(
  models: AvailableModel[],
  liveNames: string[],
  selected: string,
  state: SelectionState,
): AvailableModel[] {
  const live = models.filter((m) => liveNames.includes(m.name))
  if (state === 'auto' || state === 'available') return live
  const known = models.find((m) => m.name === selected)
  const placeholder = { name: selected, provider: '', context_window: 0, capabilities: [] }
  return [...live, { ...(known ?? placeholder), available: state === 'pending' }]
}

/** Provider for a model name: the first available entry wins, so a name listed by two
 *  providers never pins an unavailable one; falls back to the first entry (#22896). */
function providerFor(models: AvailableModel[], name: string): string {
  const entries = models.filter((m) => m.name === name)
  return (entries.find((m) => m.available) ?? entries[0])?.provider ?? ''
}

function buildOverrideFields(selected: string, provider: string, state: SelectionState): ModelOverrideFields {
  if (state !== 'available' && state !== 'pending') return {}
  return provider ? { model: selected, provider } : { model: selected }
}

function initSelection(): void {
  if (_initialized) return
  _initialized = true
  loadPersistedSelection()
  watch(selectedModel, (model) => {
    persistSelection(model)
    logger.debug('Chat model override set to: %s', model || '(auto)')
  })
}

export function useChatModelSelection() {
  const { models, availableModelNames, isLoading, error, hasFetched, fetchModels } = useAvailableModels()
  initSelection()

  // Before the first fetch settles, or loading with no models yet: nothing says the choice is invalid, so keep it.
  const pending = computed(() => !hasFetched.value || (isLoading.value && models.value.length === 0))
  const state = computed(() => selectionState(selectedModel.value, availableModelNames.value, pending.value))
  const pickerModels = computed(() =>
    buildPickerModels(models.value, availableModelNames.value, selectedModel.value, state.value),
  )
  const selectedProvider = computed<string>(() => providerFor(models.value, selectedModel.value))
  const overrideFields = computed(() =>
    buildOverrideFields(selectedModel.value, selectedProvider.value, state.value),
  )

  return { models, pickerModels, selectedModel, selectedProvider, overrideFields, isLoading, error, fetchModels }
}
