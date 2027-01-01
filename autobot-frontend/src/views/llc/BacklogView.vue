<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<template>
  <div class="llc-backlog-view">
    <div class="backlog-header">
      <div class="header-left">
        <h2 class="view-title">{{ t('llc.backlog.title') }}</h2>
        <span class="item-count">{{ t('llc.backlog.itemCount', { count: filteredItems.length }) }}</span>
      </div>
      <div class="header-actions">
        <button class="btn-primary" @click="openCreateForm">
          <svg class="btn-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4" />
          </svg>
          {{ t('llc.backlog.createWorkItem') }}
        </button>
        <button
          v-if="selectedIds.size > 0"
          class="btn-secondary"
          @click="openBulkAssign"
        >
          {{ t('llc.backlog.assignSprint', { count: selectedIds.size }) }}
        </button>
      </div>
    </div>

    <!-- Filters -->
    <div class="backlog-filters">
      <!-- #17680: a project filter, served by the API's own `project_id` -->
      <select v-model="projectFilterId" class="filter-select" :disabled="isLoadingProjects">
        <option value="">{{ t('llc.backlog.allProjects') }}</option>
        <option v-for="p in projects" :key="p.id" :value="p.id">{{ p.name }}</option>
      </select>
      <select v-model="filters.type" class="filter-select">
        <option value="">{{ t('llc.backlog.allTypes') }}</option>
        <option v-for="wt in WORK_ITEM_TYPES" :key="wt.value" :value="wt.value">{{ t(wt.labelKey) }}</option>
      </select>
      <select v-model="filters.status" class="filter-select">
        <option value="">{{ t('llc.backlog.allStatuses') }}</option>
        <option value="backlog">{{ t('llc.backlog.statusBacklog') }}</option>
        <option value="ready">{{ t('llc.backlog.statusReady') }}</option>
      </select>
      <select v-model="filters.priority" class="filter-select">
        <option value="">{{ t('llc.backlog.allPriorities') }}</option>
        <option v-for="p in PRIORITIES" :key="p.value" :value="p.value">{{ t(p.labelKey) }}</option>
      </select>
      <input
        ref="searchField"
        v-model="filters.search"
        class="filter-search"
        :placeholder="t('llc.backlog.searchPlaceholder')"
        type="text"
      />
    </div>

    <BacklogHierarchyPanel :company-id="companyId" />

    <BaseAlert v-if="loadFailed" variant="error" :message="t('llc.backlog.fetchFailed')">
      <template #actions>
        <BaseButton size="sm" variant="secondary" data-testid="retry-load" @click="refreshList">{{ t('common.retry') }}</BaseButton>
      </template>
    </BaseAlert>

    <BaseAlert v-if="createdRefreshFailed" variant="warning" :message="t('llc.backlog.createdRefreshFailed')">
      <template #actions>
        <BaseButton size="sm" variant="secondary" data-testid="retry-refresh" @click="onItemCreated">{{ t('common.retry') }}</BaseButton>
      </template>
    </BaseAlert>

    <BaseAlert v-if="openFailed" variant="error" :message="t('llc.board.itemLoadFailed')" data-testid="item-open-failed" />

    <BaseAlert v-if="reorderFailed" variant="error" :message="t('llc.board.moveFailed')" data-testid="reorder-failed" />

    <!-- Table -->
    <div ref="tableRoot" class="backlog-table-wrapper">
      <table class="backlog-table">
        <thead>
          <tr>
            <th class="col-check">
              <input
                type="checkbox"
                :checked="allSelected"
                :indeterminate="someSelected"
                @change="toggleSelectAll"
              />
            </th>
            <th class="col-id">{{ t('llc.backlog.colId') }}</th>
            <th class="col-type">{{ t('llc.backlog.colType') }}</th>
            <th class="col-title">{{ t('llc.backlog.colTitle') }}</th>
            <th class="col-priority">{{ t('llc.backlog.colPriority') }}</th>
            <th class="col-points">{{ t('llc.backlog.colPoints') }}</th>
            <th class="col-assignee">{{ t('llc.backlog.colAssignee') }}</th>
            <th class="col-sprint">{{ t('llc.backlog.colSprint') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="item in filteredItems"
            :key="item.id"
            class="backlog-row"
            :class="{ selected: selectedIds.has(item.id) }"
            :draggable="!isReordering"
            @dragstart="onDragStart(item)"
            @dragover.prevent
            @drop="onDrop(item)"
            @click="openDetail(item)"
          >
            <td class="col-check" @click.stop>
              <input
                type="checkbox"
                :checked="selectedIds.has(item.id)"
                @change="toggleSelect(item.id)"
              />
            </td>
            <td class="col-id">
              <span class="item-identifier">{{ item.identifier }}</span>
            </td>
            <td class="col-type">
              <WorkItemBadge kind="type" :value="item.type" />
            </td>
            <td class="col-title">
              <BacklogTitleCell
                :item="item"
                :busy="isReordering"
                :can-move-up="!!neighbour(item.id, -1)"
                :can-move-down="!!neighbour(item.id, 1)"
                @open="openDetail(item)"
                @move="(step, control) => moveItem(item, step, control)"
              />
            </td>
            <td class="col-priority">
              <WorkItemBadge kind="priority" :value="item.priority" />
            </td>
            <td class="col-points">{{ item.story_points ?? '—' }}</td>
            <td class="col-assignee">
              <BaseAvatar v-if="item.assignee_name" :name="item.assignee_name" size="sm" variant="primary" />
              <span v-else class="assignee-empty">—</span>
            </td>
            <td class="col-sprint">
              <span v-if="item.sprint_id" class="sprint-tag">{{ t('llc.backlog.sprintTag', { id: item.sprint_id.slice(0, 8) }) }}</span>
              <span v-else class="sprint-empty">—</span>
            </td>
          </tr>
          <tr v-if="filteredItems.length === 0 && !isLoading && !loadFailed">
            <td colspan="8" class="empty-state">{{ t('llc.backlog.noMatch') }}</td>
          </tr>
          <tr v-if="isLoading">
            <td colspan="8" class="loading-state">{{ t('llc.backlog.loading') }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <BacklogCreateModal
      :model-value="showCreateForm"
      :company-id="companyId"
      :projects="projects"
      :loading-projects="isLoadingProjects"
      :projects-failed="projectsFailed"
      :default-project-id="projectFilterId"
      @close="showCreateForm = false"
      @retry-projects="loadProjects"
      @created="onItemCreated"
    />

    <BacklogBulkAssignModal
      :model-value="showBulkAssign"
      :company-id="companyId"
      :work-item-ids="Array.from(selectedIds)"
      :projects="projects"
      :loading-projects="isLoadingProjects"
      @close="showBulkAssign = false"
      @assigned="onBulkAssigned"
    />

    <WorkItemDetail
      v-if="detailItem"
      :key="detailItem.id"
      :item="detailItem"
      :company-id="companyId"
      @close="closeDetail"
      @updated="onItemUpdated"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, nextTick, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useApiClient } from '@/plugins/api'
import { useAssignableProjects } from '@/composables/llc/useAssignableProjects'
import { useBacklogItems } from '@/composables/llc/useBacklogItems'
import { useBacklogReorder } from '@/composables/llc/useBacklogReorder'
import { useQueryTarget } from '@/composables/useQueryTarget'
import { TASK_QUERY_KEY, taskIdFromQuery } from '@/composables/workflow/workflowDeepLink'
import { createLogger } from '@/utils/debugUtils'
import WorkItemDetail from './WorkItemDetail.vue'
import WorkItemBadge from '@/components/llc/WorkItemBadge.vue'
import BacklogTitleCell from '@/components/llc/BacklogTitleCell.vue'
import BacklogCreateModal from '@/components/llc/BacklogCreateModal.vue'
import BacklogBulkAssignModal from '@/components/llc/BacklogBulkAssignModal.vue'
import BacklogHierarchyPanel from '@/components/llc/BacklogHierarchyPanel.vue'
import { BaseAlert, BaseAvatar, BaseButton } from '@autobot/ui'

const logger = createLogger('BacklogView')
const api = useApiClient()
const route = useRoute()
const { t } = useI18n()

const companyId = computed(() => route.params.companyId as string)

import { WORK_ITEM_TYPES, PRIORITIES, type WorkItem } from './workItemTypes'

const detailItem = ref<WorkItem | null>(null)
const selectedIds = ref<Set<string>>(new Set())
const draggedItem = ref<WorkItem | null>(null)

const filters = ref({ type: '', status: '', priority: '', search: '' })

// #17680: applied by the server, so kept out of `filters` (those are client-side): a client-side project
// filter would narrow an already-truncated 50-row page to an arbitrary subset.
const projectFilterId = ref('')

const showCreateForm = ref(false)
const createdRefreshFailed = ref(false) // a create worked, the list refresh after it did not (#20930)

const showBulkAssign = ref(false)

const { projects, isLoadingProjects, projectsFailed, loadProjects } = useAssignableProjects(companyId)
const { items, isLoading, loadFailed, fetchBacklog } = useBacklogItems(companyId, projectFilterId)

const filteredItems = computed(() => {
  return items.value.filter(item => {
    if (filters.value.type && item.type !== filters.value.type) return false
    if (filters.value.status && item.status !== filters.value.status) return false
    if (filters.value.priority && item.priority !== filters.value.priority) return false
    if (filters.value.search) {
      const q = filters.value.search.toLowerCase()
      if (!item.title.toLowerCase().includes(q) && !item.identifier.toLowerCase().includes(q)) return false
    }
    return true
  })
})

const { isReordering, reorderFailed, reorder, neighbour, moveBy } = useBacklogReorder(companyId, items, filteredItems)

const allSelected = computed(() =>
  filteredItems.value.length > 0 && filteredItems.value.every(i => selectedIds.value.has(i.id))
)
const someSelected = computed(() =>
  filteredItems.value.some(i => selectedIds.value.has(i.id)) && !allSelected.value
)

function toggleSelect(id: string) {
  const next = new Set(selectedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selectedIds.value = next
}

function toggleSelectAll() {
  if (allSelected.value) {
    selectedIds.value = new Set()
  } else {
    selectedIds.value = new Set(filteredItems.value.map(i => i.id))
  }
}

// A list row carries no acceptance criteria or linked PRs (`backlog.py`), so the panel always gets the item
// fetched by id, as the boards do (#14044). A row click and a `?task=<id>` chat link (#14007) share this; newest wins.
const openFailed = ref(false)
let openSeq = 0
async function openById(id: string): Promise<void> {
  const mine = ++openSeq
  openFailed.value = false
  detailItem.value = null
  try {
    const item = await api.get<WorkItem>(`/api/llc/work-items/${encodeURIComponent(id)}`)
    if (mine === openSeq) detailItem.value = item
  } catch (err) {
    logger.error('Failed to open the work item', err)
    if (mine === openSeq) openFailed.value = true
  }
}

// Focus goes back to the row's title link, found by id: the row may have been re-read or moved meanwhile.
// The drawer's own restore holds the old element, and a pointer click on the row focused nothing.
// A row that is gone (filtered out, or not in the re-read list) leaves the search field.
const tableRoot = ref<HTMLElement | null>(null)
const searchField = ref<HTMLInputElement | null>(null)
let openerId: string | null = null

function rowControl(key: string): HTMLElement | null {
  return tableRoot.value?.querySelector<HTMLElement>(`[data-row-control="${key}"]`) ?? null
}

function openDetail(row: WorkItem) {
  openerId = row.id
  void openById(row.id)
}

async function closeDetail() {
  const id = openerId
  openerId = null
  detailItem.value = null
  if (!id) return
  await nextTick()
  const target = rowControl(`open:${id}`) ?? searchField.value
  target?.focus()
}

useQueryTarget(TASK_QUERY_KEY, taskIdFromQuery, (id) => {
  openerId = null // opened by a link: no row to return to
  return openById(id)
})

function onItemUpdated(updated: WorkItem) {
  const idx = items.value.findIndex(i => i.id === updated.id)
  if (idx !== -1) items.value[idx] = updated
}

function onDragStart(item: WorkItem) {
  draggedItem.value = item
}

async function onDrop(target: WorkItem) {
  const dragged = draggedItem.value
  if (!dragged) return
  draggedItem.value = null
  await reorder(dragged.id, target.id)
}

// Moving a row in the DOM drops focus to the page; so does a rollback. Put it back, but never take it
// from something else the person has gone to meanwhile.
async function keepFocus(key: string) {
  await nextTick()
  if (document.activeElement === document.body) rowControl(key)?.focus()
}

async function moveItem(item: WorkItem, step: -1 | 1, control: string) {
  if (isReordering.value) return
  const moved = moveBy(item, step)
  await keepFocus(control)
  await moved
  await keepFocus(control)
}

function openCreateForm() {
  showCreateForm.value = true
  if (projects.value.length === 0 && !isLoadingProjects.value) loadProjects()
}

// Refetched, not prepended: the form can pick any project and the list is filtered by the server.
// Also the Retry of a failed refresh: the form is already closed then. A refresh a newer request superseded
// answers null (see useBacklogItems) and leaves the warning as the newer request set it (#21032).
async function onItemCreated() {
  showCreateForm.value = false
  await refreshList()
}

function openBulkAssign() {
  showBulkAssign.value = true
  if (projects.value.length === 0) loadProjects()
}

function onBulkAssigned() {
  selectedIds.value = new Set()
  showBulkAssign.value = false
  refreshList()
}

// A refresh whose outcome decides the "created, but the list did not refresh" warning (#21792).
async function refreshList() {
  const refreshed = await fetchBacklog()
  if (refreshed !== null) createdRefreshFailed.value = !refreshed
}

// Server-side filter, so a change is a refetch rather than a recompute.
watch(projectFilterId, () => {
  selectedIds.value = new Set()
  refreshList()
})

// Another company has other projects, sprints and items: nothing chosen for the last one may carry over (#20930).
watch(companyId, () => {
  const refetchedByFilter = projectFilterId.value !== ''
  selectedIds.value = new Set()
  projectFilterId.value = ''
  createdRefreshFailed.value = false
  openSeq++ // an item still loading belongs to the previous company
  openFailed.value = false
  detailItem.value = null
  if (!refetchedByFilter) fetchBacklog()
})

onMounted(() => {
  fetchBacklog()
  // The project filter needs the project list on load.
  loadProjects()
})
</script>

<style scoped>
.llc-backlog-view {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 1.5rem;
  gap: 1rem;
  background: var(--bg-primary);
  color: var(--text-primary);
}

.backlog-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.header-left {
  display: flex;
  align-items: baseline;
  gap: 0.75rem;
}

.view-title {
  font-size: var(--text-2xl);
  font-weight: 600;
  margin: 0;
}

.item-count {
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.header-actions {
  display: flex;
  gap: 0.5rem;
}

.backlog-filters {
  display: flex;
  gap: 0.75rem;
  flex-wrap: wrap;
}

.filter-select,
.filter-search {
  padding: 0.4rem 0.75rem;
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  background: var(--bg-surface);
  color: var(--text-primary);
  font-size: var(--text-sm);
}

.filter-search {
  flex: 1;
  min-width: 200px;
}

.backlog-table-wrapper {
  flex: 1;
  overflow: auto;
  border: 1px solid var(--border-default);
  border-radius: 0.5rem;
}

.backlog-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--text-sm);
}

.backlog-table th {
  padding: 0.625rem 0.75rem;
  text-align: left;
  font-weight: 600;
  background: var(--bg-elevated);
  border-bottom: 1px solid var(--border-default);
  white-space: nowrap;
}

.backlog-row {
  border-bottom: 1px solid var(--border-default);
  cursor: pointer;
  transition: background 0.1s;
}

.backlog-row:hover {
  background: var(--bg-hover);
}

.backlog-row.selected {
  background: var(--color-primary-subtle, var(--backlogview-selected-row-bg));
}

.backlog-table td {
  padding: 0.625rem 0.75rem;
}

.col-check { width: 2.5rem; }
.col-id { width: 6rem; }
.col-type { width: 6rem; }
.col-priority { width: 7rem; }
.col-points { width: 5rem; text-align: center; }
.col-assignee { width: 5rem; text-align: center; }
.col-sprint { width: 9rem; }

.item-identifier {
  font-family: monospace;
  font-size: 0.8rem;
  color: var(--text-secondary);
}


.sprint-tag {
  font-size: var(--text-xs);
  padding: 0.125rem 0.5rem;
  background: var(--backlogview-sprint-tag-bg);
  color: var(--backlogview-sprint-tag-text);
  border-radius: 0.25rem;
}

.empty-state,
.loading-state {
  text-align: center;
  padding: 2rem;
  color: var(--text-secondary);
}

.btn-primary {
  display: inline-flex;
  align-items: center;
  gap: 0.375rem;
  padding: 0.5rem 1rem;
  background: var(--color-primary);
  color: var(--text-on-primary);
  border: none;
  border-radius: 0.375rem;
  font-size: var(--text-sm);
  font-weight: 500;
  cursor: pointer;
  transition: background 0.15s;
}

.btn-primary:hover:not(:disabled) {
  background: var(--color-primary-hover);
}

.btn-primary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.btn-secondary {
  display: inline-flex;
  align-items: center;
  gap: 0.375rem;
  padding: 0.5rem 1rem;
  background: var(--bg-surface);
  color: var(--text-primary);
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  font-size: var(--text-sm);
  font-weight: 500;
  cursor: pointer;
  transition: background 0.15s;
}

.btn-secondary:hover {
  background: var(--bg-hover);
}

.btn-icon {
  width: 1rem;
  height: 1rem;
}
</style>
