<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<template>
  <div class="kanban-board-view">
    <div class="kanban-header">
      <h2 class="view-title">{{ $t('llc.kanban.title') }}</h2>
      <div class="header-controls">
        <label class="swimlane-toggle">
          <input type="checkbox" v-model="swimlaneEnabled" />
          <span>{{ $t('llc.kanban.groupByAssignee') }}</span>
        </label>
      </div>
    </div>


    <div v-if="moveError" class="board-load-error" role="alert">
      <span class="board-load-error-text">{{ $t('llc.board.moveFailed') }}</span>
      <span class="board-load-error-detail">{{ moveError }}</span>
    </div>

    <!-- #14064: a load failure used to be logged only, so the board rendered
         empty — indistinguishable from a board with no cards. -->
    <div v-if="loadError" class="board-load-error" role="alert">
      <span class="board-load-error-text">{{ $t('llc.board.loadFailed') }}</span>
      <span class="board-load-error-detail">{{ loadError }}</span>
      <button type="button" class="board-load-error-retry" @click="fetchBoard()">
        {{ $t('llc.board.retry') }}
      </button>
    </div>
    <div class="board-layout">
      <div
        v-for="col in columns"
        :key="col.id"
        class="kanban-column"
        @dragover.prevent
        @drop="onDrop(col.id)"
      >
        <div
          class="column-header"
          :class="{
            'wip-warn': isWipWarn(col),
            'wip-exceeded': isWipExceeded(col),
          }"
        >
          <span class="column-title">{{ col.name }}</span>
          <div class="column-meta">
            <span class="column-count">{{ itemsByColumn(col.id).length }}</span>
            <span v-if="col.wip_limit" class="wip-limit" :title="$t('llc.kanban.wipLimit', { limit: col.wip_limit })">
              / {{ col.wip_limit }}
            </span>
          </div>
        </div>

        <template v-if="swimlaneEnabled">
          <!-- Human swimlane -->
          <div class="swimlane">
            <div class="swimlane-label">
              <svg class="lane-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
                  d="M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z" />
              </svg>
              {{ $t('llc.kanban.human') }}
            </div>
            <div class="lane-cards">
              <div
                v-for="item in humanItems(col.id)"
                :key="item.id"
                class="work-card"
                :draggable="!isMoving(item.id)"
                :aria-busy="isMoving(item.id)"
                @dragstart="onDragStart(item)"
                @click="openDetail(item)"
              >
                <KanbanCard :item="item" />
                <span v-if="isMoving(item.id)" class="lane-empty" role="status">{{ $t('llc.kanban.moving') }}</span>
              </div>
              <div v-if="humanItems(col.id).length === 0" class="lane-empty">—</div>
            </div>
          </div>

          <!-- Agent swimlane -->
          <div class="swimlane">
            <div class="swimlane-label">
              <svg class="lane-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
                  d="M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z" />
              </svg>
              {{ $t('llc.kanban.agent') }}
            </div>
            <div class="lane-cards">
              <div
                v-for="item in agentItems(col.id)"
                :key="item.id"
                class="work-card"
                :draggable="!isMoving(item.id)"
                :aria-busy="isMoving(item.id)"
                @dragstart="onDragStart(item)"
                @click="openDetail(item)"
              >
                <KanbanCard :item="item" />
                <span v-if="isMoving(item.id)" class="lane-empty" role="status">{{ $t('llc.kanban.moving') }}</span>
              </div>
              <div v-if="agentItems(col.id).length === 0" class="lane-empty">—</div>
            </div>
          </div>
        </template>

        <template v-else>
          <div class="column-cards">
            <div
              v-for="item in itemsByColumn(col.id)"
              :key="item.id"
              class="work-card"
              :draggable="!isMoving(item.id)"
              :aria-busy="isMoving(item.id)"
              @dragstart="onDragStart(item)"
              @click="openDetail(item)"
            >
              <KanbanCard :item="item" />
              <span v-if="isMoving(item.id)" class="lane-empty" role="status">{{ $t('llc.kanban.moving') }}</span>
            </div>
            <div v-if="itemsByColumn(col.id).length === 0" class="column-empty">
              {{ $t('llc.kanban.dropHere') }}
            </div>
          </div>
        </template>
      </div>
    </div>

    <!-- #14044: the board holds summaries, so opening a card fetches the full
         item. Show that it is happening, and show a failure rather than an
         empty panel. -->
    <div v-if="detailLoading" class="detail-fetch-state" role="status">
      {{ $t('llc.board.loadingItem') }}
    </div>
    <div v-else-if="detailError" class="detail-fetch-state detail-fetch-error" role="alert">
      {{ $t('llc.board.itemLoadFailed') }} — {{ detailError }}
    </div>
    <WorkItemDetail
      v-else-if="detailItem"
      :item="detailItem"
      :company-id="companyId"
      @close="detailItem = null"
      @updated="onItemUpdated"
    />
    <HandoffModal v-if="reviewDialog" v-bind="reviewDialog" />
  </div>
</template>

<script setup lang="ts">
import { BaseAvatar } from '@autobot/ui'
import { ref, computed, onMounted, defineComponent, h } from 'vue'
import { useRoute } from 'vue-router'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import WorkItemDetail from './WorkItemDetail.vue'
import { moveFailureText } from './boardMoveRefusal'
import HandoffModal from '@/components/llc/HandoffModal.vue'
import { useReviewDrop, type BoardColumn } from '@/composables/llc/useReviewDrop'
import WorkItemBadge from '@/components/llc/WorkItemBadge.vue'
import { useEventBus } from '@/composables/useEventBus'
import { coalescedRead } from '@/utils/coalescedRead'
import { useI18n } from 'vue-i18n'

const logger = createLogger('KanbanBoardView')
const api = useApiClient()
const route = useRoute()
const live = useEventBus()
const { t } = useI18n()

const companyId = computed(() => route.params.companyId as string)
const boardId = computed(() => route.params.boardId as string)

import type { BoardCard, WorkItem, WorkItemSummary } from './workItemTypes'


const columns = ref<BoardColumn[]>([])
const items = ref<BoardCard[]>([])
// #14064: a load failure was only logged, so it rendered as an empty board.
const loadError = ref<string | null>(null)
const moveError = ref<string | null>(null)
const isLoading = ref(false)
const detailItem = ref<WorkItem | null>(null)
const detailLoading = ref(false)
const detailError = ref<string | null>(null)
const draggedItem = ref<BoardCard | null>(null)
const swimlaneEnabled = ref(false)
const { reviewDialog, takeReviewDrop } = useReviewDrop(companyId, fetchBoard, message => (moveError.value = message))

function itemsByColumn(colId: string) {
  return items.value.filter(i => i.column_id === colId)
}

function humanItems(colId: string) {
  return items.value.filter(i => i.column_id === colId && i.assignee_type === 'user')
}

function agentItems(colId: string) {
  return items.value.filter(i => i.column_id === colId && i.assignee_type === 'agent')
}

function isWipWarn(col: BoardColumn) {
  if (!col.wip_limit) return false
  const count = itemsByColumn(col.id).length
  return count >= col.wip_limit * 0.8 && count < col.wip_limit
}

function isWipExceeded(col: BoardColumn) {
  if (!col.wip_limit) return false
  return itemsByColumn(col.id).length >= col.wip_limit
}

/**
 * #14044: the board only has an 11-field summary, so opening a card must
 * fetch the item. Previously this assigned the summary straight into
 * `detailItem`, and every detail-only field — description, labels,
 * acceptance criteria, reviewers, linked PRs — read as undefined and rendered
 * blank. The panel looked like a work item with nothing written in it.
 */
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
 * The detail panel emits a full item; the board list holds summaries. Copy
 * across only the fields the summary declares, so a board card cannot start
 * carrying detail fields that `WorkItemSummary` says are not there (#14075).
 */
function onItemUpdated(updated: WorkItem) {
  const idx = items.value.findIndex(i => i.id === updated.id)
  if (idx === -1) return
  const current = items.value[idx]
  items.value[idx] = {
    ...current,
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

// Cards whose move request is still in flight (#20930): locked, so a second move cannot start from a
// column the first one has not settled, and a rollback cannot restore a stale one.
const movingIds = ref<Set<string>>(new Set())
const isMoving = (id: string) => movingIds.value.has(id)
// Cards a live event moved while their own move was in flight: the server's answer, newer than our snapshot (#21792).
const liveMovedIds = new Set<string>()

function setMoving(id: string, moving: boolean) {
  const next = new Set(movingIds.value)
  if (moving) next.add(id)
  else next.delete(id)
  movingIds.value = next
}

function onDragStart(item: BoardCard) {
  if (isMoving(item.id)) return
  draggedItem.value = item
}

async function onDrop(colId: string) {
  if (!draggedItem.value || draggedItem.value.column_id === colId || isMoving(draggedItem.value.id)) return
  const item = draggedItem.value
  draggedItem.value = null
  moveError.value = null
  const target = columns.value.find(c => c.id === colId)
  if (takeReviewDrop(target, item.id, itemsByColumn(colId).length)) return // #21645
  const prevCol = item.column_id
  item.column_id = colId
  liveMovedIds.delete(item.id)
  setMoving(item.id, true)
  try {
    await api.post<unknown>(`/api/llc/boards/${boardId.value}/move`, {
      work_item_id: item.id,
      column_id: colId,
    })
  } catch (err) {
    logger.error('Move failed', err)
    // The CURRENT card, by id: a refetch may have replaced the object captured above, and rolling that one back
    // leaves the card in the refused column. A live update that placed it elsewhere since is newer: leave it.
    const current = items.value.find(i => i.id === item.id)
    if (current && current.column_id === colId && !liveMovedIds.has(item.id)) current.column_id = prevCol
    moveError.value = moveFailureText(err, t)
  } finally {
    liveMovedIds.delete(item.id)
    setMoving(item.id, false)
  }
}

// Live board updates via the canonical /ws/live event bus (channel board:{id}).
function subscribeBoard() {
  live.subscribe(`board:${boardId.value}`, (ev) => {
    const wid = ev.payload?.work_item_id as string | undefined
    const col = ev.payload?.column_id as string | undefined
    if (!wid || !col) return
    const item = items.value.find(i => i.id === wid)
    if (!item) return
    item.column_id = col
    if (isMoving(wid)) liveMovedIds.add(wid)
  }, coalescedRead(fetchBoard)) // resync: read again (#24556)
}

async function fetchBoard() {
  isLoading.value = true
  // #14064: cleared here, not in the catch, so a stale banner cannot outlive a successful reload.
  loadError.value = null
  const bid = boardId.value // an answer for a former board is dropped (#24556)
  try {
    const [boardData, itemsData] = await Promise.all([
      api.get<{ columns: BoardColumn[] }>(`/api/llc/boards/${bid}`),
      // GH#13993: the board-items endpoint nests items inside each column —
      // there is no top-level `items` key. Flatten before storing.
      // #14075: the endpoint sends an 11-field summary, not a WorkItem.
      api.get<{ columns: Array<{ id: string; items: BoardCard[] }> }>(`/api/llc/boards/${bid}/items`),
    ])
    if (bid !== boardId.value) return
    columns.value = boardData.columns ?? []
    items.value = (itemsData.columns ?? []).flatMap(col => col.items ?? [])
  } catch (err) {
    // #14064: a swallowed failure rendered as an empty board — indistinguishable
    // from a board that genuinely has no cards. Surface it and offer a retry.
    logger.error('Failed to load board', err)
    loadError.value = err instanceof Error ? err.message : String(err)
  } finally {
    isLoading.value = false
  }
}

// Inline card component to avoid extra file
const KanbanCard = defineComponent({
  props: { item: { type: Object as () => BoardCard, required: true } },
  setup(props) {    return () => h('div', { class: 'kanban-card-inner' }, [
      h('div', { class: 'card-header-row' }, [
        h('span', { class: 'card-id' }, props.item.identifier),
        h(WorkItemBadge, { kind: 'type', value: props.item.type, size: 'xs' }),
        props.item.linked_pr_urls?.length
          ? h('span', { class: 'pr-badge', title: t('llc.kanban.prLinked', { count: props.item.linked_pr_urls.length }) }, '🔗')
          : null,
      ]),
      h('p', { class: 'card-title' }, props.item.title),
      h('div', { class: 'card-footer-row' }, [
        h(WorkItemBadge, { kind: 'priority', value: props.item.priority, variant: 'dot', size: 'xs' }),
        props.item.story_points ? h('span', { class: 'card-pts' }, String(props.item.story_points)) : null,
        props.item.assignee_name
          ? h(BaseAvatar, { class: 'card-avatar', name: props.item.assignee_name, size: 'xs', variant: 'primary' })
          : null,
      ]),
    ])
  },
})

onMounted(async () => {
  await fetchBoard()
  subscribeBoard()
})
</script>

<style scoped>
.kanban-board-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 1.5rem;
  gap: 1rem;
  background: var(--bg-primary);
  color: var(--text-primary);
}

.kanban-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.view-title {
  margin: 0;
  font-size: var(--text-2xl);
  font-weight: 600;
}

.swimlane-toggle {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  font-size: var(--text-sm);
  cursor: pointer;
  user-select: none;
}

.board-layout {
  display: flex;
  gap: 0.75rem;
  flex: 1;
  min-height: 0;
  overflow-x: auto;
  align-items: flex-start;
}

.kanban-column {
  flex: 0 0 240px;
  background: var(--bg-elevated);
  border-radius: 0.5rem;
  border: 1px solid var(--border-default);
  display: flex;
  flex-direction: column;
  /* #10750 C2: bounded by .board-layout height, not the viewport */
  min-height: 0;
  max-height: 100%;
}

.column-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0.625rem 0.875rem;
  font-weight: 600;
  font-size: var(--text-sm);
  border-bottom: 1px solid var(--border-default);
  border-radius: 0.5rem 0.5rem 0 0;
  transition: background 0.15s;
}

.column-header.wip-warn {
  background: var(--kanban-wip-warn-bg);
  color: var(--kanban-wip-warn-text);
}

.column-header.wip-exceeded {
  background: var(--kanban-wip-exceeded-bg);
  color: var(--kanban-wip-exceeded-text);
}

.column-meta {
  display: flex;
  align-items: center;
  gap: 0.25rem;
}

.column-count {
  font-size: var(--text-xs);
  font-weight: 700;
}

.wip-limit {
  font-size: 0.7rem;
  color: var(--text-secondary);
}

.column-cards {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 0.5rem;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.swimlane {
  border-bottom: 1px solid var(--border-default);
  padding: 0.5rem;
}

.swimlane:last-child {
  border-bottom: none;
}

.swimlane-label {
  display: flex;
  align-items: center;
  gap: 0.375rem;
  font-size: 0.7rem;
  font-weight: 600;
  color: var(--text-secondary);
  text-transform: uppercase;
  letter-spacing: 0.05em;
  margin-bottom: 0.375rem;
}

.lane-icon {
  width: 0.875rem;
  height: 0.875rem;
}

.lane-cards {
  display: flex;
  flex-direction: column;
  gap: 0.375rem;
}

.lane-empty {
  font-size: var(--text-xs);
  color: var(--text-secondary);
  text-align: center;
  padding: 0.5rem;
}

.work-card {
  cursor: grab;
}

.work-card[aria-busy='true'] {
  opacity: 0.6;
}

.work-card:active {
  cursor: grabbing;
}

.kanban-card-inner {
  background: var(--bg-surface);
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  padding: 0.5rem 0.625rem;
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  transition: box-shadow 0.15s;
}

.kanban-card-inner:hover {
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.08);
}

.card-header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.card-id {
  font-family: monospace;
  font-size: 0.65rem;
  color: var(--text-secondary);
}

.pr-badge {
  font-size: 0.7rem;
  cursor: help;
  opacity: 0.8;
  transition: opacity 0.15s;
}

.pr-badge:hover {
  opacity: 1;
}

.card-title {
  margin: 0;
  font-size: 0.78rem;
  line-height: 1.35;
}

.card-footer-row {
  display: flex;
  align-items: center;
  gap: 0.375rem;
}

.card-pts {
  font-size: 0.65rem;
  font-weight: 600;
  background: var(--bg-elevated);
  padding: 0.1rem 0.35rem;
  border-radius: 0.2rem;
}

.card-avatar {
  margin-left: auto;
}

.column-empty {
  text-align: center;
  padding: 1.5rem 0.5rem;
  font-size: var(--text-xs);
  color: var(--text-secondary);
  border: 2px dashed var(--border-default);
  border-radius: 0.375rem;
  margin: 0.5rem;
}


</style>
