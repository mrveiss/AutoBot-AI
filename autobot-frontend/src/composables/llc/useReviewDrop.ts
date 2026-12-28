// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #21645: a card dropped into a review column is not moved. The reviewer is named first, in the handoff dialog,
// and the handoff moves the item. Shared by the Kanban and sprint boards.
import { computed, ref, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useNotificationBus } from '@/composables/useNotificationBus'
import { entersReview } from '@/views/llc/boardMoveRefusal'

// GH#13993: the board endpoint (`_board_response` in llc/api/boards.py) emits
// `name`/`status_filter`, never `title`/`status_mapping`.
export interface BoardColumn {
  id: string
  name: string
  status_filter?: string[]
  wip_limit?: number | null
}

export function useReviewDrop(
  companyId: Ref<string>,
  reload: () => Promise<void>,
  onFull?: (message: string) => void,
) {
  const { t } = useI18n()
  const { showToast } = useNotificationBus()
  const reviewItemId = ref<string | null>(null)

  /** Takes over a drop into review and returns true; any other column is left to the board's own move. */
  function takeReviewDrop(column: BoardColumn | undefined, itemId: string, count: number): boolean {
    if (!entersReview(column)) return false
    // The handoff skips the move route, so the column's WIP limit is checked here.
    if (column?.wip_limit && count >= column.wip_limit) {
      const message = t('llc.board.moveRefusedWipFull')
      if (onFull) onFull(message)
      else showToast(message, 'warning')
    } else {
      reviewItemId.value = itemId
    }
    return true
  }

  /** Props and listeners of the `HandoffModal`, or null while no drop is waiting for its reviewer. */
  const reviewDialog = computed(() =>
    reviewItemId.value
      ? {
          workItemId: reviewItemId.value,
          companyId: companyId.value,
          direction: 'to_human' as const,
          onClose: () => {
            reviewItemId.value = null
          },
          // The handoff moved the item; reload so the card sits where the server has it.
          onDone: () => {
            reviewItemId.value = null
            void reload()
          },
        }
      : null,
  )

  return { reviewDialog, takeReviewDrop }
}
