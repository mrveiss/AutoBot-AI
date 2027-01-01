// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Moving a card to another column, shared by the Kanban and sprint boards. A drop and the card's menu
// (#24517) go through one `moveCard`: same call, same rollback, same refusals, same "moving" guard.
import { nextTick, ref, watch, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useAnnounce } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { useReviewDrop, type BoardColumn } from '@/composables/llc/useReviewDrop'
import { createLogger } from '@/utils/debugUtils'
import { moveFailureText } from '@/views/llc/boardMoveRefusal'
import type { BoardCard } from '@/views/llc/workItemTypes'

const logger = createLogger('useBoardCardMove')

export interface BoardCardMoveOptions {
  companyId: Ref<string>
  boardId: Readonly<Ref<string>>
  items: Ref<BoardCard[]>
  columns: Readonly<Ref<BoardColumn[]>>
  reload: () => Promise<void>
  focusMoveControl: (id: string) => void
  keepFocus: (id: string) => Promise<void>
}

/**
 * Waits one task. By then the board is redrawn and a closing menu's content, with its focus trap, is gone.
 * The menu hands focus back LATER, from timers of its own (reka-ui 2.11.0). That is harmless: it aims at the
 * button that opened it, which is either drawn anew (so the old one is detached) or the one focused here.
 * Before the review dialog it is that same button; the dialog takes focus after its enter transition.
 */
async function menuClosed(): Promise<void> {
  await nextTick()
  await new Promise(resolve => setTimeout(resolve, 0))
}

export function useBoardCardMove(options: BoardCardMoveOptions) {
  const { companyId, boardId, items, columns, reload, focusMoveControl, keepFocus } = options
  const api = useApiClient()
  const { t } = useI18n()
  const { announce } = useAnnounce()
  const moveError = ref<string | null>(null)
  const draggedItem = ref<BoardCard | null>(null)
  // Cards whose move request is still in flight (#20930): locked, so a second move cannot start from a
  // column the first one has not settled, and a rollback cannot restore a stale one.
  const movingIds = ref<Set<string>>(new Set())
  const isMoving = (id: string) => movingIds.value.has(id)
  // Cards a live event moved while their own move was in flight: the server's answer, newer than our snapshot (#21792).
  const liveMovedIds = new Set<string>()
  const onLiveMove = (id: string) => { if (isMoving(id)) liveMovedIds.add(id) }
  const cardById = (id: string) => items.value.find(i => i.id === id)
  // A move into review waits for the handoff dialog; this is the one it will have made.
  let handoff: { id: string; columnId: string } | null = null
  const { reviewDialog, takeReviewDrop } = useReviewDrop(
    companyId, reloadAfterHandoff, message => (moveError.value = message),
  )

  function setMoving(id: string, moving: boolean) {
    const next = new Set(movingIds.value)
    if (moving) next.add(id)
    else next.delete(id)
    movingIds.value = next
  }

  function announceMoved(card: BoardCard, columnId: string) {
    const column = columns.value.find(c => c.id === columnId)?.name ?? ''
    announce(t('llc.board.cardMoved', { title: card.title, column }))
  }

  async function reloadAfterHandoff() {
    const move = handoff
    handoff = null
    await reload()
    if (!move) return
    const card = cardById(move.id)
    if (card?.column_id === move.columnId) announceMoved(card, move.columnId)
    await keepFocus(move.id)
  }

  async function moveCard(id: string, columnId: string) {
    const card = cardById(id)
    if (!card || card.column_id === columnId || isMoving(id)) return
    moveError.value = null
    const target = columns.value.find(c => c.id === columnId)
    const count = items.value.filter(i => i.column_id === columnId).length
    if (takeReviewDrop(target, id, count)) { // #21645
      handoff = { id, columnId }
      return
    }
    await send(card, columnId)
  }

  async function send(card: BoardCard, columnId: string) {
    const { id, column_id: previous } = card
    card.column_id = columnId
    liveMovedIds.delete(id)
    setMoving(id, true)
    try {
      await api.post<unknown>(`/api/llc/boards/${boardId.value}/move`, { work_item_id: id, column_id: columnId })
      announceMoved(card, columnId)
    } catch (err) {
      logger.error('Move failed', err)
      rollBack(id, columnId, previous)
      moveError.value = moveFailureText(err, t)
    } finally {
      liveMovedIds.delete(id)
      setMoving(id, false)
    }
  }

  // The CURRENT card, by id: a refetch may have replaced the object moved, and rolling that one back leaves
  // the card in the refused column. A live update that placed it elsewhere since is newer: leave it.
  function rollBack(id: string, refused: string, previous: string) {
    const current = cardById(id)
    if (current && current.column_id === refused && !liveMovedIds.has(id)) current.column_id = previous
  }

  function onDragStart(card: BoardCard) {
    if (!isMoving(card.id)) draggedItem.value = card
  }

  async function onDrop(columnId: string) {
    const dragged = draggedItem.value
    if (!dragged || dragged.column_id === columnId || isMoving(dragged.id)) return
    draggedItem.value = null
    await moveCard(dragged.id, columnId)
  }

  /** The other columns; one without a status takes no card (`BoardService.move_item`). */
  function moveTargets(card: BoardCard): BoardColumn[] {
    return columns.value.filter(c => c.id !== card.column_id && (c.status_filter?.length ?? 1) > 0)
  }

  async function moveFromMenu(id: string, columnId: string) {
    await menuClosed()
    focusMoveControl(id) // so a dialog the move opens returns focus to the card
    const moved = moveCard(id, columnId)
    await keepFocus(id)
    await moved
    await keepFocus(id)
  }

  // A live update can move or remove the card under an open menu, and the menu goes with it.
  const menuCardId = ref<string | null>(null)
  function onMenuToggle(id: string, open: boolean) {
    if (open) menuCardId.value = id
    else if (menuCardId.value === id) menuCardId.value = null
  }
  function placeOfMenuCard(): string {
    const card = menuCardId.value ? cardById(menuCardId.value) : undefined
    return card ? `${card.column_id}:${card.assignee_type}` : ''
  }
  watch([menuCardId, placeOfMenuCard], async ([id, place], [before, oldPlace]) => {
    if (!id || id !== before || place === oldPlace) return
    await menuClosed()
    // A change that redraws nothing leaves the menu open with focus in it: keep watching that card.
    if (document.activeElement !== document.body) return
    menuCardId.value = null
    await keepFocus(id)
  })

  return {
    moveError, reviewDialog, isMoving, onLiveMove, moveCard, onDragStart, onDrop,
    moveTargets, moveFromMenu, onMenuToggle,
  }
}
