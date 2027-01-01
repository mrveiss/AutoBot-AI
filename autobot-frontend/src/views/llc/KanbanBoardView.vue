<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<template>
  <div class="kanban-board-view">
    <PageHeader :class="PAGE_HEADER_CLASS" :level="2" size="xl" :title="$t('llc.kanban.title')">
      <template #actions>
        <label class="swimlane-toggle">
          <input type="checkbox" v-model="swimlaneEnabled" />
          <span>{{ $t('llc.kanban.groupByAssignee') }}</span>
        </label>
      </template>
    </PageHeader>

    <BaseAlert v-if="addNotice" variant="warning" :message="addNotice" data-testid="add-card-notice" />
    <div v-if="moveError" class="board-load-error" role="alert">
      <span class="board-load-error-text">{{ $t('llc.board.moveFailed') }}</span>
      <span class="board-load-error-detail">{{ moveError }}</span>
    </div>

    <!-- #14064: a load failure used to be logged only, so the board rendered
         empty — indistinguishable from a board with no cards. -->
    <div v-if="loadError" class="board-load-error" role="alert">
      <span class="board-load-error-text">{{ $t('llc.board.loadFailed') }}</span>
      <span class="board-load-error-detail">{{ loadError }}</span>
      <BaseButton variant="secondary" size="sm" class="board-load-error-retry" @click="fetchBoard()">
        {{ $t('llc.board.retry') }}
      </BaseButton>
    </div>
    <div ref="boardRoot" class="board-layout" tabindex="-1" role="group" :aria-label="$t('llc.kanban.title')">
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
            <BoardAddCardButton v-if="projectId && (col.status_filter?.length ?? 1) > 0" :column="col" @click="openAdd(col.id)" />
          </div>
        </div>

        <template v-if="swimlaneEnabled">
          <div v-for="lane in lanesOf(col.id)" :key="lane.key" class="swimlane" :data-lane="lane.key">
            <div class="swimlane-label">
              <svg class="lane-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="lane.icon" />
              </svg>
              {{ $t(lane.labelKey) }}
            </div>
            <div class="lane-cards">
              <BoardWorkCard
                v-for="item in lane.items"
                :key="item.id"
                :item="item"
                :busy="isMoving(item.id)"
                :columns="moveTargets(item)"
                @dragstart="onDragStart(item)"
                @open="openDetail(item)"
                @move="moveFromMenu(item.id, $event)"
                @toggle="onMenuToggle(item.id, $event)"
              />
              <div v-if="lane.items.length === 0" class="lane-empty">—</div>
            </div>
          </div>
        </template>

        <template v-else>
          <div class="column-cards">
            <BoardWorkCard
              v-for="item in itemsByColumn(col.id)"
              :key="item.id"
              :item="item"
              :busy="isMoving(item.id)"
              :columns="moveTargets(item)"
              @dragstart="onDragStart(item)"
              @open="openDetail(item)"
              @move="moveFromMenu(item.id, $event)"
              @toggle="onMenuToggle(item.id, $event)"
            />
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
      @close="closeDetail"
      @updated="onItemUpdated"
    />
    <HandoffModal v-if="reviewDialog" v-bind="reviewDialog" />
    <BoardAddCardModal
      v-if="addColumn && projectId"
      :column="addColumn"
      :company-id="companyId"
      :project-id="projectId"
      @close="closeAdd"
      @created="onCardCreated"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { BaseAlert, BaseButton, PageHeader } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import BoardAddCardButton from '@/components/llc/BoardAddCardButton.vue'
import BoardAddCardModal from '@/components/llc/BoardAddCardModal.vue'
import { PAGE_HEADER_CLASS } from '@/components/llc/controlClass'
import { useBoardAddCard } from '@/composables/llc/useBoardAddCard'
import { createLogger } from '@/utils/debugUtils'
import WorkItemDetail from './WorkItemDetail.vue'
import HandoffModal from '@/components/llc/HandoffModal.vue'
import type { BoardColumn } from '@/composables/llc/useReviewDrop'
import { useBoardCardMove } from '@/composables/llc/useBoardCardMove'
import { useBoardCardPanel } from '@/composables/llc/useBoardCardPanel'
import BoardWorkCard from '@/components/llc/BoardWorkCard.vue'
import { useBoardLiveCards } from '@/composables/llc/useBoardLiveCards'

const logger = createLogger('KanbanBoardView')
const api = useApiClient()
const route = useRoute()

const companyId = computed(() => route.params.companyId as string)
const boardId = computed(() => route.params.boardId as string)

import { cardAfterUpdate, type BoardCard, type WorkItem } from './workItemTypes'


const columns = ref<BoardColumn[]>([])
const items = ref<BoardCard[]>([])
// A card added here goes into the board's project; a board without one takes none (#12695).
const projectId = ref<string | null>(null)
// #14064: a load failure was only logged, so it rendered as an empty board.
const loadError = ref<string | null>(null)
const isLoading = ref(false)
const swimlaneEnabled = ref(false)
const {
  boardRoot, detailItem, detailLoading, detailError, openDetail, closeDetail, focusControl, focusMoveControl, keepFocus,
} = useBoardCardPanel()
const {
  moveError, reviewDialog, isMoving, onLiveMove, onDragStart, onDrop, moveTargets, moveFromMenu, onMenuToggle,
} = useBoardCardMove({ companyId, boardId, items, columns, reload: fetchBoard, focusMoveControl, keepFocus })
const { addColumn, addNotice, openAdd, closeAdd, onCardCreated } =
  useBoardAddCard({ columns, items, moveError, reload: fetchBoard, moveFromMenu, focusControl })

function itemsByColumn(colId: string) {
  return items.value.filter(i => i.column_id === colId)
}

// The lanes of a grouped column. Every card is in exactly one: whatever is neither a person's nor an
// agent's is unassigned, and that lane shows only when it has a card (#24530).
const LANES = [
  {
    key: 'user', labelKey: 'llc.kanban.human',
    icon: 'M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z',
  },
  {
    key: 'agent', labelKey: 'llc.kanban.agent',
    icon: 'M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z',
  },
  {
    key: 'unassigned', labelKey: 'llc.executorRollup.class.unassigned',
    icon: 'M8.228 9c.549-1.165 2.03-2 3.772-2 2.21 0 4 1.343 4 3 0 1.4-1.278 2.575-3.006 2.907-.542.104-.994.54-.994 1.093m0 3h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z',
  },
]

const laneOf = (card: BoardCard) =>
  card.assignee_type === 'user' || card.assignee_type === 'agent' ? card.assignee_type : 'unassigned'

function lanesOf(colId: string) {
  const cards = itemsByColumn(colId)
  return LANES.map(lane => ({ ...lane, items: cards.filter(card => laneOf(card) === lane.key) }))
    .filter(lane => lane.key !== 'unassigned' || lane.items.length > 0)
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

/** The detail panel saved: redraw the card from the fields a summary holds (#14075). */
function onItemUpdated(updated: WorkItem) {
  const idx = items.value.findIndex(i => i.id === updated.id)
  if (idx === -1) return
  items.value[idx] = cardAfterUpdate(items.value[idx], updated)
  noteSaved(updated.id)
  if (detailItem.value?.id === updated.id) detailItem.value = updated
}

// Live updates on the canonical /ws/live bus (channel board:{id}).
const { subscribeBoard, noteSaved } = useBoardLiveCards({ boardId, items, isMoving, onLiveMove })

async function fetchBoard() {
  isLoading.value = true
  // #14064: cleared here, not in the catch, so a retry starts from a clean
  // slate and a stale banner cannot outlive a successful reload.
  loadError.value = null
  try {
    const [boardData, itemsData] = await Promise.all([
      api.get<{ columns: BoardColumn[]; project_id?: string | null }>(`/api/llc/boards/${boardId.value}`),
      // GH#13993: the board-items endpoint nests items inside each column —
      // there is no top-level `items` key. Flatten before storing.
      // #14075: the endpoint sends a summary, not a WorkItem.
      api.get<{ columns: Array<{ id: string; items: BoardCard[] }> }>(`/api/llc/boards/${boardId.value}/items`),
    ])
    columns.value = boardData.columns ?? []
    projectId.value = boardData.project_id ?? null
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

onMounted(async () => {
  await fetchBoard()
  subscribeBoard()
})
// useLiveEvents auto-unsubscribes on unmount.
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
