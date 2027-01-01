// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #24526: what the Kanban and sprint boards share: loading the cards, opening one, moving one (#20930, #21792,
// #20508, #21645) and the live board channel.
import { onMounted, ref, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import { useLiveEvents } from '@/composables/useLiveEvents'
import { useKanbanBoardsApi } from '@/composables/llc/useKanbanBoardsApi'
import { useReviewDrop, type BoardColumn } from '@/composables/llc/useReviewDrop'
import { moveFailureText } from '@/views/llc/boardMoveRefusal'
import type { BoardCard, WorkItem } from '@/views/llc/workItemTypes'

const logger = createLogger('useWorkBoard')

export interface BoardResponse {
  columns: BoardColumn[]
  sprint_id?: string | null
}

/** Reads what only one kind of board shows, and returns the step that puts it on screen. */
export type BoardExtraLoader = (board: BoardResponse) => Promise<() => void>

/**
 * The board only has an 11-field summary, so opening a card reads the full item (#14044).
 */
function useBoardDetail(items: Ref<BoardCard[]>) {
  const api = useApiClient()
  const detailItem = ref<WorkItem | null>(null)
  const detailLoading = ref(false)
  const detailError = ref<string | null>(null)

  async function openDetail(summary: BoardCard) {
    detailItem.value = null
    detailError.value = null
    detailLoading.value = true
    try {
      detailItem.value = await api.get<WorkItem>(`/api/llc/work-items/${summary.id}`)
    } catch (err) {
      logger.error('Failed to load work item', err)
      detailError.value = err instanceof Error ? err.message : String(err)
    } finally {
      detailLoading.value = false
    }
  }

  /**
   * The detail panel emits a full item; the board list holds summaries. Copy across only the fields the summary
   * declares, so a board card cannot start carrying detail fields that `WorkItemSummary` lacks (#14075).
   */
  function onItemUpdated(updated: WorkItem) {
    const idx = items.value.findIndex(i => i.id === updated.id)
    if (idx === -1) return
    items.value[idx] = {
      ...items.value[idx],
      title: updated.title,
      type: updated.type,
      status: updated.status,
      priority: updated.priority,
      story_points: updated.story_points,
      assignee_agent_id: updated.assignee_agent_id ?? null,
      assignee_user_id: updated.assignee_user_id ?? null,
      assignee_type: updated.assignee_type ?? null,
    }
    if (detailItem.value?.id === updated.id) detailItem.value = updated
  }

  return { detailItem, detailLoading, detailError, openDetail, onItemUpdated }
}

/** Cards whose move request is still in flight (#20930): locked, so a second move cannot start. */
function useMovingCards() {
  const movingIds = ref<Set<string>>(new Set())
  const isMoving = (id: string) => movingIds.value.has(id)

  function setMoving(id: string, moving: boolean) {
    const next = new Set(movingIds.value)
    if (moving) next.add(id)
    else next.delete(id)
    movingIds.value = next
  }

  return { isMoving, setMoving }
}

interface BoardState {
  companyId: Ref<string>
  boardId: Ref<string>
  columns: Ref<BoardColumn[]>
  items: Ref<BoardCard[]>
  itemsByColumn: (columnId: string) => BoardCard[]
  reload: () => Promise<void>
}

function useBoardMoves({ companyId, boardId, columns, items, itemsByColumn, reload }: BoardState) {
  const { t } = useI18n()
  const { moveItem } = useKanbanBoardsApi()
  const { isMoving, setMoving } = useMovingCards()
  const moveError = ref<string | null>(null)
  const draggedItem = ref<BoardCard | null>(null)
  const { reviewDialog, takeReviewDrop } = useReviewDrop(companyId, reload, message => (moveError.value = message))
  // Cards a live event moved while their own move was in flight: the server's answer, newer than ours (#21792).
  const liveMovedIds = new Set<string>()

  function onDragStart(item: BoardCard) {
    if (isMoving(item.id)) return
    draggedItem.value = item
  }

  // The CURRENT card, by id: a refetch may have replaced the object that was dragged, and rolling that one back
  // leaves the card in the refused column. A live update that placed it elsewhere since is newer: leave it.
  function rollBack(id: string, from: string, to: string) {
    const current = items.value.find(i => i.id === id)
    if (current && current.column_id === to && !liveMovedIds.has(id)) current.column_id = from
  }

  async function onDrop(colId: string) {
    const item = draggedItem.value
    if (!item || item.column_id === colId || isMoving(item.id)) return
    draggedItem.value = null
    moveError.value = null
    const target = columns.value.find(c => c.id === colId)
    if (takeReviewDrop(target, item.id, itemsByColumn(colId).length)) return // #21645
    const prevCol = item.column_id
    item.column_id = colId
    liveMovedIds.delete(item.id)
    setMoving(item.id, true)
    try {
      await moveItem(boardId.value, item.id, colId)
    } catch (err) {
      logger.error('Move failed', err)
      rollBack(item.id, prevCol, colId)
      moveError.value = moveFailureText(err, t)
    } finally {
      liveMovedIds.delete(item.id)
      setMoving(item.id, false)
    }
  }

  /** A `/ws/live` board event says where a card now is. */
  function applyLiveMove(id: string, colId: string) {
    const item = items.value.find(i => i.id === id)
    if (!item) return
    item.column_id = colId
    if (isMoving(id)) liveMovedIds.add(id)
  }

  return { moveError, reviewDialog, isMoving, onDragStart, onDrop, applyLiveMove }
}

export function useWorkBoard(companyId: Ref<string>, boardId: Ref<string>, loadExtra?: BoardExtraLoader) {
  const api = useApiClient()
  const live = useLiveEvents()
  const columns = ref<BoardColumn[]>([])
  const items = ref<BoardCard[]>([])
  // #14064: a load failure must not look like an empty board.
  const loadError = ref<string | null>(null)
  const isLoading = ref(false)
  const itemsByColumn = (colId: string) => items.value.filter(i => i.column_id === colId)

  async function fetchBoard() {
    isLoading.value = true
    loadError.value = null
    try {
      const boardRead = api.get<BoardResponse>(`/api/llc/boards/${boardId.value}`)
      // The items are nested per column (GH#13993), as 11-field summaries (#14075).
      const [board, itemsData, applyExtra] = await Promise.all([
        boardRead,
        api.get<{ columns: Array<{ id: string; items: BoardCard[] }> }>(`/api/llc/boards/${boardId.value}/items`),
        loadExtra ? boardRead.then(loadExtra) : undefined,
      ])
      columns.value = board.columns ?? []
      items.value = (itemsData.columns ?? []).flatMap(col => col.items ?? [])
      applyExtra?.()
    } catch (err) {
      logger.error('Failed to load board', err)
      loadError.value = err instanceof Error ? err.message : String(err)
    } finally {
      isLoading.value = false
    }
  }

  const detail = useBoardDetail(items)
  const moves = useBoardMoves({ companyId, boardId, columns, items, itemsByColumn, reload: fetchBoard })

  // Live board updates via the canonical /ws/live event bus (channel board:{id}); useLiveEvents unsubscribes.
  function subscribeBoard() {
    live.subscribe(`board:${boardId.value}`, (ev) => {
      const id = ev.payload?.work_item_id as string | undefined
      const col = ev.payload?.column_id as string | undefined
      if (id && col) moves.applyLiveMove(id, col)
    })
  }

  onMounted(async () => {
    await fetchBoard()
    subscribeBoard()
  })

  return { columns, items, itemsByColumn, loadError, isLoading, fetchBoard, ...detail, ...moves }
}
