// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { onBeforeUnmount, onMounted, ref, type Ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import type { UnsavedText } from '@/composables/useInlineEdit'

/** What the guard needs to know of the component that holds the typed text. */
export interface UnsavedSource {
  drafts: UnsavedText[]
  settle: () => Promise<void>
}

/**
 * Nothing the user typed is dropped without asking: not by leaving the page, and not by an
 * action that asks `mayDiscard` first. `asking` holds the texts to show while the question is open.
 */
export function useUnsavedGuard(source: Ref<UnsavedSource | null>) {
  const asking = ref<string[] | null>(null)
  let decide: ((discard: boolean) => void) | null = null

  function answer(discard: boolean) {
    asking.value = null
    decide?.(discard)
    decide = null
  }

  /** True when no typed text is left once running saves have ended, or the user gives it up. */
  async function mayDiscard(): Promise<boolean> {
    await source.value?.settle()
    const texts = source.value?.drafts.map((draft) => draft.text) ?? []
    if (!texts.length) return true
    answer(false) // a second question replaces the first
    asking.value = texts
    return new Promise((resolve) => { decide = resolve })
  }

  function onBeforeUnload(event: BeforeUnloadEvent) {
    if (source.value?.drafts.length) event.preventDefault()
  }

  onBeforeRouteLeave(mayDiscard)
  onMounted(() => window.addEventListener('beforeunload', onBeforeUnload))
  onBeforeUnmount(() => {
    window.removeEventListener('beforeunload', onBeforeUnload)
    answer(false)
  })

  return { asking, answer, mayDiscard }
}
