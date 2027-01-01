// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// "Add card" on the Kanban and sprint boards (#12695). The create route takes no status, so a new item is
// always in the backlog; the board then moves it to the column it was added from, through the same move as
// the card's menu. The move's refusals (WIP limit, permission) and the review handoff therefore apply.
import { computed, nextTick, ref, type Ref } from 'vue'
import type { BoardColumn } from '@/composables/llc/useReviewDrop'

export interface BoardAddCardOptions {
  columns: Readonly<Ref<BoardColumn[]>>
  reload: () => Promise<void>
  moveFromMenu: (id: string, columnId: string) => Promise<void>
  focusControl: (key: string) => void
}

export function useBoardAddCard({ columns, reload, moveFromMenu, focusControl }: BoardAddCardOptions) {
  const addingTo = ref<string | null>(null)
  const addColumn = computed(() => columns.value.find(c => c.id === addingTo.value) ?? null)

  function openAdd(columnId: string) {
    addingTo.value = columnId
  }

  /** Cancelled: focus goes back to the button that opened the form. */
  async function closeAdd() {
    const columnId = addingTo.value
    addingTo.value = null
    if (!columnId) return
    await nextTick()
    focusControl(`add:${columnId}`)
  }

  async function onCardCreated(card: { id: string }) {
    const columnId = addingTo.value
    addingTo.value = null
    await reload()
    if (columnId) await moveFromMenu(card.id, columnId)
  }

  return { addColumn, openAdd, closeAdd, onCardCreated }
}
