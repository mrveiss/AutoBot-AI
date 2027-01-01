// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// "Add card" on the Kanban and sprint boards (#12695). The create route takes no status, so a new item is
// always in the backlog; the board then moves it to the column it was added from, through the same move as
// the card's menu. The move's refusals (WIP limit, permission) and the review handoff therefore apply.
// A card the reread board does not hold (the reread failed, or answers without it) cannot be moved; that
// it was created is then said in `addNotice`.
import { computed, nextTick, ref, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import type { BoardColumn } from '@/composables/llc/useReviewDrop'
import type { BoardCard } from '@/views/llc/workItemTypes'

export interface BoardAddCardOptions {
  columns: Readonly<Ref<BoardColumn[]>>
  items: Readonly<Ref<BoardCard[]>>
  moveError: Ref<string | null>
  reload: () => Promise<void>
  moveFromMenu: (id: string, columnId: string) => Promise<void>
  focusControl: (key: string) => void
}

export function useBoardAddCard(options: BoardAddCardOptions) {
  const { columns, items, moveError, reload, moveFromMenu, focusControl } = options
  const { t } = useI18n()
  const addingTo = ref<string | null>(null)
  const addNotice = ref<string | null>(null)
  const addColumn = computed(() => columns.value.find(c => c.id === addingTo.value) ?? null)

  function openAdd(columnId: string) {
    addNotice.value = null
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

  async function onCardCreated(card: { id: string; title: string }) {
    const columnId = addingTo.value
    addingTo.value = null
    moveError.value = null // an earlier refusal is not about this card
    await reload()
    if (!items.value.some(i => i.id === card.id)) {
      addNotice.value = t('llc.board.addedNotShown', { title: card.title })
    } else if (columnId) {
      await moveFromMenu(card.id, columnId)
    }
  }

  return { addColumn, addNotice, openAdd, closeAdd, onCardCreated }
}
