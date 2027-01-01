// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The live updates of one board (`board:{id}`), for the Kanban and Sprint views (#24503).
// An event carries ids only: it places the card in its column and asks for that one card to be read again.
// A null column takes the card off, as a reload would show it; a column for a card not here brings it (back).
// Events for one card within `CARD_REREAD_DELAY_MS` share a read, only the LATEST read of a card is applied,
// and a card whose own move is in flight is read once that move has settled (#20930, #21792).
import { onUnmounted, type Ref } from 'vue'
import { useApiClient } from '@/plugins/api'
import { useLiveEvents } from '@/composables/useLiveEvents'
import { createLogger } from '@/utils/debugUtils'
import { cardAfterUpdate, type BoardCard, type WorkItem } from '@/views/llc/workItemTypes'

const logger = createLogger('useBoardLiveCards')

export const CARD_REREAD_DELAY_MS = 300

export interface BoardLiveCardsOptions {
  boardId: Readonly<Ref<string>>
  items: Ref<BoardCard[]>
  isMoving: (id: string) => boolean
  onLiveMove?: (id: string) => void
}

export function useBoardLiveCards({ boardId, items, isMoving, onLiveMove }: BoardLiveCardsOptions) {
  const api = useApiClient()
  const live = useLiveEvents()
  const waiting = new Map<string, ReturnType<typeof setTimeout>>()
  const latest = new Map<string, number>()
  const reading = new Set<string>()
  // Cards an event placed on this board that it does not hold yet, with their column.
  const arriving = new Map<string, string>()
  let unmounted = false

  function readSoon(id: string) {
    if (unmounted || waiting.has(id)) return
    waiting.set(id, setTimeout(() => void readCard(id), CARD_REREAD_DELAY_MS))
  }

  /** Take the next read number of a card: every earlier answer is then too old to apply. */
  function supersede(id: string): number {
    const next = (latest.get(id) ?? 0) + 1
    latest.set(id, next)
    return next
  }

  async function readCard(id: string) {
    waiting.delete(id)
    if (isMoving(id)) return readSoon(id)
    const mine = supersede(id)
    const list = items.value
    reading.add(id)
    try {
      const item = await api.get<WorkItem>(`/api/llc/work-items/${id}`)
      if (unmounted || latest.get(id) !== mine) return
      // A move or a reload of the board began meanwhile: this answer may be older than what is on screen.
      if (isMoving(id) || items.value !== list) return readSoon(id)
      apply(id, item)
    } catch (err) {
      // Gone, or out of this viewer's reach: the card stays as it was. `arriving` stays too, for a read that waits.
      logger.warn('Failed to read a changed card again', err)
    } finally {
      if (latest.get(id) === mine) reading.delete(id)
    }
  }

  function apply(id: string, item: WorkItem) {
    const card = items.value.find(i => i.id === id)
    const column = arriving.get(id)
    arriving.delete(id)
    // In place: a pending move holds this object for its rollback. `column_id` stays as it is.
    if (card) Object.assign(card, cardAfterUpdate(card, item))
    else if (column) {
      items.value.push(cardAfterUpdate({ id, identifier: item.identifier, column_id: column } as BoardCard, item))
    }
  }

  /** No column shows the item any more: drop the card and every read of it that is waiting or under way. */
  function takeOff(id: string) {
    clearTimeout(waiting.get(id))
    waiting.delete(id)
    arriving.delete(id)
    reading.delete(id)
    supersede(id)
    const at = items.value.findIndex(i => i.id === id)
    if (at !== -1) items.value.splice(at, 1)
    onLiveMove?.(id) // a move in flight must not roll back over this
  }

  /** The viewer saved this item themselves: a read already under way may predate it, so read once more. */
  function noteSaved(id: string) {
    if (!reading.delete(id)) return
    supersede(id)
    readSoon(id)
  }

  /** Auto-unsubscribes on unmount (`useLiveEvents`). */
  function subscribeBoard() {
    live.subscribe(`board:${boardId.value}`, (ev) => {
      const wid = ev.payload?.work_item_id as string | undefined
      const col = ev.payload?.column_id as string | null | undefined
      if (!wid || col === undefined) return
      if (col === null) return takeOff(wid)
      const card = items.value.find(i => i.id === wid)
      if (card) card.column_id = col
      else arriving.set(wid, col)
      onLiveMove?.(wid)
      readSoon(wid)
    })
  }

  onUnmounted(() => {
    unmounted = true
    waiting.forEach(clearTimeout)
    waiting.clear()
  })

  return { subscribeBoard, noteSaved }
}
