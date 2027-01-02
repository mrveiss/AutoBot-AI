// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useModelPicker — shared multi-model picker wiring (#10755, dedupe #10718).
 *
 * Both MultiModelChat and BenchmarkView build a checkbox picker from the live
 * /api/models list and seed the selection once that list loads. This composable
 * centralises that identical wiring:
 *   - fetch the model list on mount (fire-and-forget; empty until it resolves,
 *     so the picker never renders fake/hardcoded models),
 *   - expose `availableModels` = union of live `provider/model` specs + any current selection
 *     (a persisted choice stays selectable even if its provider is briefly down),
 *   - name the provider in every spec, so a model id holding '/' is not read as one (#23844); a
 *     saved bare name is mapped through the list once it loads, and kept, marked unavailable, if absent,
 *   - seed `selectedModels` from the live list exactly once, and only while the
 *     caller has no choice yet (default guard: selection is empty). Because
 *     callers back `selectedModels` with a persisted (localStorage) ref via
 *     useMultiModelCompare, this guard also respects a persisted choice.
 *
 * The `models` ref is re-exported for callers that need per-model metadata
 * (e.g. MultiModelChat's context-window labels); BenchmarkView ignores it.
 */

import { computed, watch, onMounted, type ComputedRef, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useAvailableModels, type AvailableModel } from './useAvailableModels'

export interface UseModelPickerOptions {
  /**
   * Seed the selection only when this returns true. Defaults to "selection is
   * empty", which — with a persisted selection ref — also means "no persisted
   * choice yet".
   */
  shouldSeed?: () => boolean
}

export interface UseModelPickerReturn {
  /** Full model metadata list (name, provider, context_window, …). */
  models: Ref<AvailableModel[]>
  /** Picker list of `provider/model` specs: live available ones ∪ current selection. */
  availableModels: ComputedRef<string[]>
  /** What the page shows for a spec: the model's name, with its provider only where two list the name. */
  modelLabel: (spec: string) => string
  /** True when the loaded list does not offer this spec. */
  isUnavailable: (spec: string) => boolean
  /** Re-fetch the live model list. */
  fetchModels: () => Promise<void>
}

/** What the compare route is sent for a listed model. */
export function modelSpec(model: AvailableModel): string {
  return `${model.provider}/${model.name}`
}

/**
 * A saved selection as a spec of the list: itself when it is one or names a provider asked for the list (which may be
 * down: the choice stays that provider's), else the model of that name, if listed.
 */
function toSpec(saved: string, list: AvailableModel[], asked: string[]): string {
  if (list.some((m) => modelSpec(m) === saved) || asked.some((name) => saved.startsWith(`${name}/`))) return saved
  const named = list.find((m) => m.name === saved && m.available) ?? list.find((m) => m.name === saved)
  return named ? modelSpec(named) : saved
}

export function useModelPicker(
  selectedModels: Ref<string[]>,
  options: UseModelPickerOptions = {},
): UseModelPickerReturn {
  const { t } = useI18n()
  const { models, providersQueried, providersErrored, hasFetched, error, fetchModels } = useAvailableModels()
  const availableSpecs = computed(() => models.value.filter((m) => m.available).map(modelSpec))

  const shouldSeed = options.shouldSeed ?? (() => selectedModels.value.length === 0)

  // Picker list: live available models plus any previously-stored selections
  // (so a persisted choice stays selectable even if a provider is briefly down).
  // Before the fetch resolves this is empty — the picker renders no fake models.
  const availableModels = computed<string[]>(() =>
    Array.from(new Set<string>([...availableSpecs.value, ...selectedModels.value])),
  )

  // Seed the selection from the live list once it loads, but only when the user
  // has no choice yet. The watcher handles the async fetch timing.
  watch(availableSpecs, (specs) => {
    if (shouldSeed() && specs.length > 0) {
      selectedModels.value = [...specs]
    }
  })

  // A selection saved as a bare model name takes its provider from the list.
  watch(models, (list) => {
    const asked = [...providersQueried.value, ...providersErrored.value]
    const mapped = Array.from(new Set(selectedModels.value.map((saved) => toSpec(saved, list, asked))))
    if (mapped.join('\n') !== selectedModels.value.join('\n')) selectedModels.value = mapped
  })

  function modelLabel(spec: string): string {
    const model = models.value.find((m) => modelSpec(m) === spec)
    if (!model) return spec
    const shared = models.value.some((m) => m.name === model.name && m.provider !== model.provider)
    return shared ? t('chat.compare.modelFromProvider', { model: model.name, provider: model.provider }) : model.name
  }

  function isUnavailable(spec: string): boolean {
    return hasFetched.value && !error.value && !availableSpecs.value.includes(spec)
  }

  onMounted(() => {
    fetchModels().catch(() => {})
  })

  return { models, availableModels, modelLabel, isUnavailable, fetchModels }
}
