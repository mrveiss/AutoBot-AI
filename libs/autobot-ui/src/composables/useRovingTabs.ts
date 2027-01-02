// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * @autobot/ui — WAI-ARIA tab-strip keyboard handling, once for every tabbed view (#18681).
 *
 * Arrows move between tabs (wrapping), Home/End jump, and focus follows the
 * selection. The caller binds `tabEls` with `ref="tabEls"` on the tab buttons.
 */

import { nextTick, ref, type Ref } from 'vue'

import { ownValue } from '../utils/ownValue'

export interface RovingTab<Id extends string> {
  id: Id
}

export function useRovingTabs<Id extends string>(tabs: Readonly<Ref<readonly RovingTab<Id>[]>>, active: Ref<Id>) {
  const tabEls = ref<HTMLButtonElement[]>([])

  function onTabKey(event: KeyboardEvent, index: number): void {
    const count = tabs.value.length
    const moves: Record<string, number> = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: count - 1 }
    const target = ownValue(moves, event.key, undefined)
    if (target === undefined) return
    event.preventDefault()
    const next = (target + count) % count
    active.value = tabs.value[next].id
    nextTick(() => tabEls.value[next]?.focus())
  }

  return { tabEls, onTabKey }
}

/** Counts appear once a section is readable; an unread section never shows "(0)". */
export function readableCount(section: { state: string; rows: readonly unknown[] }): string {
  return section.state === 'ready' ? ` (${section.rows.length})` : ''
}
