<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<!-- Author: mrveiss -->
<!--
  GH#11355: Company OS Routines console.

  Operator UI for the LLC routines backend (GH#8229, autobot-backend/llc/api/routines.py):
  list / create / edit / pause-resume / delete cron-scheduled routines, trigger an
  immediate run, and browse per-routine run history. Company-scoped via the :companyId
  route param so the LlcSidebar stays mounted (#10750 B3).
-->
<template>
  <div class="routines-view">
    <PageHeader class="routines-header" :class="PAGE_HEADER_CLASS" :level="2" size="xl" :title="$t('llc.routines.title')">
      <template #actions>
        <BaseButton v-if="isLoading || loadError || routines.length" variant="primary" @click="openCreate">{{ $t('llc.routines.newRoutine') }}</BaseButton>
      </template>
    </PageHeader>

    <div v-if="isLoading && routines.length === 0" class="state-msg">{{ $t('llc.routines.loading') }}</div>
    <div v-else-if="loadError" class="state-msg state-error">{{ loadError }}</div>
    <ListEmptyState v-else-if="routines.length === 0" icon="clock" :title="$t('llc.routines.empty')" :action-label="$t('llc.routines.newRoutine')" data-testid="routines-empty" @action="openCreate" />

    <div v-else class="routines-grid-wrapper">
      <table class="routines-grid">
        <thead>
          <tr>
            <th>{{ $t('llc.routines.colName') }}</th>
            <th>{{ $t('llc.routines.colSchedule') }}</th>
            <th>{{ $t('llc.routines.colProduces') }}</th>
            <th>{{ $t('llc.routines.colStatus') }}</th>
            <th>{{ $t('llc.routines.colLastFired') }}</th>
            <th>{{ $t('llc.routines.colActions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="routine in routines"
            :key="routine.id"
            class="routine-row"
            @click="openHistory(routine)"
          >
            <td class="routine-name">
              <span class="name-text">{{ routine.name }}</span>
              <span v-if="routine.description" class="name-desc">{{ routine.description }}</span>
            </td>
            <td>{{ scheduleSummary(routineSpec(routine)) }}</td>
            <td>{{ producesLabel(routine.produces) }}</td>
            <td>
              <span class="status-badge" :class="`status-${routine.status}`">{{ statusLabel(routine.status) }}</span>
            </td>
            <td class="routine-fired">{{ displayDate(routine.last_fired_at) }}</td>
            <td class="routine-actions" @click.stop>
              <BaseButton
                variant="secondary"
                size="sm"
                :disabled="routine.status !== 'active' || triggering.has(routine.id)"
                :title="$t('llc.routines.triggerHint')"
                @click="triggerRoutine(routine)"
              >
                {{ triggering.has(routine.id) ? $t('llc.routines.triggering') : $t('llc.routines.trigger') }}
              </BaseButton>
              <BaseDropdownMenu :items="menuItems(routine)" size="sm" align="end" @select="onMenuSelect($event, routine)">
                <template #trigger>
                  <BaseButton
                    variant="ghost"
                    size="sm"
                    :aria-label="$t('llc.boards.actionsFor', { name: routine.name })"
                    :data-row-control="`menu:${routine.id}`"
                  >
                    <Icon name="ellipsis-h" />
                  </BaseButton>
                </template>
              </BaseDropdownMenu>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- Create / edit modal -->
    <BaseModal
      :model-value="editorOpen"
      :title="editingId ? $t('llc.routines.editTitle') : $t('llc.routines.createTitle')"
      width="32rem"
      scrollable
      :close-label="$t('common.close')"
      @update:model-value="closeEditor"
    >
      <form class="modal-body" @submit.prevent="submitEditor">
        <label class="field">
          <span>{{ $t('llc.routines.fieldName') }}</span>
          <input v-model="form.name" type="text" required :placeholder="$t('llc.routines.fieldNamePlaceholder')" />
        </label>
        <label class="field">
          <span>{{ $t('llc.routines.fieldDescription') }}</span>
          <input v-model="form.description" type="text" />
        </label>
        <SchedulePickerField v-model="form.schedule" :company-id="companyId" @update:valid="scheduleValid = $event" />
        <label class="field">
          <span>{{ $t('llc.routines.fieldAssignee') }}</span>
          <select v-model="form.assignee_agent_id">
            <option :value="null">{{ $t('llc.routines.assigneeUnset') }}</option>
            <option v-for="agent in agents" :key="agent.id" :value="agent.id">{{ agentOptionText(agent, agentLabels, t('llc.agent.cannotRun')) }}</option>
          </select>
        </label>
        <label class="field">
          <span>{{ $t('llc.routines.fieldProduces') }}</span>
          <select v-model="form.produces">
            <option value="new_work_item">{{ $t('llc.routines.producesNewWorkItem') }}</option>
            <option value="updates_recurring">{{ $t('llc.routines.producesUpdatesRecurring') }}</option>
          </select>
        </label>
        <label v-if="form.produces === 'new_work_item'" class="field">
          <span>{{ $t('llc.routines.fieldWorkItemTitle') }}</span>
          <input v-model="form.workItemTitle" type="text" :placeholder="$t('llc.routines.fieldWorkItemTitlePlaceholder')" />
        </label>
        <p v-if="editorError" class="state-error">{{ editorError }}</p>
        <div class="modal-actions">
          <BaseButton variant="secondary" @click="closeEditor">{{ $t('common.cancel') }}</BaseButton>
          <BaseButton type="submit" variant="primary" :disabled="saving || !scheduleValid">
            {{ saving ? $t('llc.routines.saving') : $t('llc.routines.save') }}
          </BaseButton>
        </div>
      </form>
    </BaseModal>

    <!-- Run history drawer -->
    <BaseDrawer
      :model-value="selectedRoutine !== null"
      :title="$t('llc.routines.runHistoryTitle', { name: selectedRoutine?.name ?? '' })"
      width="28rem"
      :close-label="$t('common.close')"
      @update:model-value="closeHistory"
    >
      <div v-if="historyLoading" class="state-msg">{{ $t('llc.routines.loadingRuns') }}</div>
      <div v-else-if="historyError" class="state-msg state-error">{{ historyError }}</div>
      <EmptyState v-else-if="runHistory.length === 0" compact :title="$t('llc.routines.noRuns')" data-testid="routine-runs-empty" />
      <div v-else class="run-list">
        <div v-for="run in runHistory" :key="run.id" class="run-item">
          <span class="status-badge" :class="`status-run-${run.status}`">{{ runStatusLabel(run.status) }}</span>
          <span class="run-date">{{ displayDate(run.started_at ?? run.created_at) }}</span>
          <span v-if="run.finished_at" class="run-duration">
            {{ formatDuration(run.started_at, run.finished_at) }}
          </span>
          <span v-if="run.work_item_id" class="run-wi">{{ $t('llc.routines.producedWorkItem') }}</span>
        </div>
      </div>
    </BaseDrawer>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, nextTick, onMounted } from 'vue'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import { formatDateTime, formatDuration } from '@/utils/formatHelpers'
import { useI18n } from 'vue-i18n'
import { useLatestRequest } from '@/composables/useLatestRequest'
import {
  BaseButton, BaseDrawer, BaseDropdownMenu, BaseModal, EmptyState, PageHeader, type MenuItem, type ScheduleSpec,
} from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { PAGE_HEADER_CLASS } from '@/components/llc/controlClass'
import ListEmptyState from '@/components/llc/ListEmptyState.vue'
import SchedulePickerField from '@/components/schedule/SchedulePickerField.vue'
import { agentLabelMap, agentOptionText, type LabelledAgent } from '@/composables/llc/agentLabels'
import { routineSpec, schedulePayload, scheduleRefusalText, useScheduleSummary } from '@/composables/useSchedule'

const props = defineProps<{ companyId?: string }>()

const logger = createLogger('RoutinesView')
const api = useApiClient()
const { t } = useI18n()
const scheduleSummary = useScheduleSummary()
const scheduleValid = ref(true)

interface Routine {
  id: string
  company_id: string
  name: string
  description?: string | null
  cron_schedule: string
  /** Stored schedule contract (#18432); absent on routines created before it. */
  schedule_spec?: ScheduleSpec | null
  assignee_agent_id?: string | null
  status: 'active' | 'paused' | 'archived'
  produces: 'new_work_item' | 'updates_recurring'
  work_item_template?: Record<string, unknown> | null
  last_fired_at?: string | null
}

interface RoutineRun {
  id: string
  routine_id: string
  work_item_id?: string | null
  status: string
  started_at?: string | null
  finished_at?: string | null
  created_at: string
}

// #20507/#22580: `id` is re-keyed to `org_node_id` on load (the assignee keyspace): option value, :key, labels agree.
type Agent = LabelledAgent

const routines = ref<Routine[]>([])
const agents = ref<Agent[]>([])
const agentLabels = computed(() => agentLabelMap(agents.value))
const isLoading = ref(false)
const loadError = ref('')
const triggering = ref<Set<string>>(new Set())
const mutating = ref<Set<string>>(new Set())

const selectedRoutine = ref<Routine | null>(null)
const runHistory = ref<RoutineRun[]>([])
const historyLoading = ref(false)
const historyError = ref('')
// Per-request token: closing and reopening the same routine must also discard the earlier response.
const historyRequest = useLatestRequest()

const editorOpen = ref(false)
const editingId = ref<string | null>(null)
const saving = ref(false)
const editorError = ref('')
const form = ref({
  name: '',
  description: '',
  schedule: null as ScheduleSpec | null,
  assignee_agent_id: null as string | null,
  produces: 'new_work_item' as Routine['produces'],
  workItemTitle: '',
})

// Reuse the shared formatters (utils/formatHelpers.ts) rather than re-rolling
// them; this thin wrapper only supplies the em-dash empty-state placeholder.
function displayDate(iso?: string | null) {
  return formatDateTime(iso) || '—'
}

function statusLabel(status: Routine['status']) {
  return t(`llc.routines.status_${status}`)
}

function producesLabel(produces: Routine['produces']) {
  return produces === 'new_work_item'
    ? t('llc.routines.producesNewWorkItem')
    : t('llc.routines.producesUpdatesRecurring')
}

// Backend run statuses (llc/scheduler/routine_scheduler.py); an unmapped one shows raw, never empty.
const RUN_STATUS_KEYS = ['queued', 'running', 'succeeded', 'failed', 'completed']
function runStatusLabel(status: string) {
  return RUN_STATUS_KEYS.includes(status) ? t(`llc.routines.runStatus_${status}`) : status
}

async function loadRoutines() {
  if (!props.companyId) return
  isLoading.value = true
  loadError.value = ''
  try {
    routines.value = await api.get<Routine[]>(`/api/llc/companies/${props.companyId}/routines`)
  } catch (err) {
    logger.error('Failed to load routines', err)
    loadError.value = t('llc.routines.loadFailed')
  } finally {
    isLoading.value = false
  }
}

async function loadAgents() {
  if (!props.companyId) return
  try {
    const rows = await api.get<(Agent & { org_node_id: string })[]>(`/api/llc/agents?company_id=${props.companyId}`)
    agents.value = rows.map((a) => ({ ...a, id: a.org_node_id }))
  } catch (err) {
    logger.error('Failed to load agents', err)
  }
}

function openCreate() {
  editingId.value = null
  editorError.value = ''
  form.value = {
    name: '',
    description: '',
    schedule: null,
    assignee_agent_id: null,
    produces: 'new_work_item',
    workItemTitle: '',
  }
  editorOpen.value = true
}

function openEdit(routine: Routine) {
  editingId.value = routine.id
  editorError.value = ''
  form.value = {
    name: routine.name,
    description: routine.description ?? '',
    schedule: routineSpec(routine),
    assignee_agent_id: routine.assignee_agent_id ?? null,
    produces: routine.produces,
    workItemTitle: (routine.work_item_template?.title as string) ?? '',
  }
  editorOpen.value = true
}

/** The editor was opened from a menu item that is gone by now, so focus goes back to the menu button (#12703). */
async function closeEditor() {
  editorOpen.value = false
  if (!editingId.value) return
  await nextTick()
  document.querySelector<HTMLElement>(`[data-row-control="menu:${editingId.value}"]`)?.focus()
}

function menuItems(routine: Routine): MenuItem[] {
  const busy = mutating.value.has(routine.id)
  return [
    { key: 'edit', label: t('llc.routines.edit') },
    { key: 'toggle', label: t(routine.status === 'active' ? 'llc.routines.pause' : 'llc.routines.resume'), disabled: busy },
    { key: 'archive', label: t('llc.routines.archive'), variant: 'danger', disabled: busy },
  ]
}

function onMenuSelect(key: string, routine: Routine): void {
  if (key === 'edit') openEdit(routine)
  else if (key === 'toggle') void toggleStatus(routine)
  else if (key === 'archive') void removeRoutine(routine)
}

function buildPayload() {
  const f = form.value
  const payload: Record<string, unknown> = {
    name: f.name,
    description: f.description || null,
    // Exactly ONE of cron_schedule / schedule_spec (the server refuses both); a bare cron means UTC.
    ...schedulePayload(f.schedule),
    assignee_agent_id: f.assignee_agent_id || null,
    produces: f.produces,
  }
  if (f.produces === 'new_work_item' && f.workItemTitle) {
    payload.work_item_template = { title: f.workItemTitle }
  }
  return payload
}

async function submitEditor() {
  if (!props.companyId) return
  saving.value = true
  editorError.value = ''
  try {
    if (editingId.value) {
      await api.patch<Routine>(`/api/llc/routines/${editingId.value}`, buildPayload())
    } else {
      await api.post<Routine>(`/api/llc/companies/${props.companyId}/routines`, buildPayload())
    }
    editorOpen.value = false
    await loadRoutines()
  } catch (err) {
    logger.error('Failed to save routine', err)
    editorError.value = scheduleRefusalText(err, (key, params) => t(key, params ?? {})) ?? t('llc.routines.saveFailed')
  } finally {
    saving.value = false
  }
}

async function triggerRoutine(routine: Routine) {
  const next = new Set(triggering.value)
  next.add(routine.id)
  triggering.value = next
  try {
    await api.post(`/api/llc/routines/${routine.id}/trigger`, {})
  } catch (err) {
    logger.error('Failed to trigger routine', err)
  } finally {
    const done = new Set(triggering.value)
    done.delete(routine.id)
    triggering.value = done
  }
}

async function toggleStatus(routine: Routine) {
  const nextStatus = routine.status === 'active' ? 'paused' : 'active'
  const next = new Set(mutating.value)
  next.add(routine.id)
  mutating.value = next
  try {
    await api.patch<Routine>(`/api/llc/routines/${routine.id}`, { status: nextStatus })
    await loadRoutines()
  } catch (err) {
    logger.error('Failed to toggle routine status', err)
    const reason = scheduleRefusalText(err, (key, params) => t(key, params ?? {}))
    if (reason) (openEdit(routine), (editorError.value = reason)) // a spent one-off: pick a new time
  } finally {
    const done = new Set(mutating.value)
    done.delete(routine.id)
    mutating.value = done
  }
}

async function removeRoutine(routine: Routine) {
  if (!window.confirm(t('llc.routines.confirmArchive', { name: routine.name }))) return
  const next = new Set(mutating.value)
  next.add(routine.id)
  mutating.value = next
  try {
    await api.delete(`/api/llc/routines/${routine.id}`)
    await loadRoutines()
  } catch (err) {
    logger.error('Failed to delete routine', err)
  } finally {
    const done = new Set(mutating.value)
    done.delete(routine.id)
    mutating.value = done
  }
}

function closeHistory() {
  historyRequest.invalidate()
  historyLoading.value = false
  selectedRoutine.value = null
}

async function openHistory(routine: Routine) {
  const token = historyRequest.begin()
  selectedRoutine.value = routine
  historyLoading.value = true
  historyError.value = ''
  runHistory.value = []
  try {
    const runs = await api.get<RoutineRun[]>(`/api/llc/routines/${routine.id}/runs`)
    if (historyRequest.isCurrent(token)) runHistory.value = runs
  } catch (err) {
    logger.error('Failed to load routine runs', err)
    if (historyRequest.isCurrent(token)) historyError.value = t('llc.routines.loadRunsFailed')
  } finally {
    if (historyRequest.isCurrent(token)) historyLoading.value = false
  }
}

onMounted(() => {
  void loadRoutines()
  void loadAgents()
})
</script>

<style scoped>
/* Ember semantic tokens with fallbacks so non-ember themes stay legible. */
.routines-view {
  padding: 1rem 1.25rem;
}

.routines-header {
  margin-bottom: 1rem;
}

.state-msg {
  padding: 1.5rem 0;
  color: var(--text-muted);
}

.state-error {
  color: var(--alert-text);
}

.routines-grid-wrapper {
  overflow-x: auto;
}

.routines-grid {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--text-sm);
}

.routines-grid th {
  text-align: left;
  padding: 0.5rem 0.75rem;
  font-size: 0.6875rem;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--text-muted);
  border-bottom: 1px solid var(--border-default);
}

.routine-row {
  cursor: pointer;
  border-bottom: 1px solid var(--border-subtle);
}

.routine-row:hover {
  background: var(--bg-hover);
}

.routines-grid td {
  padding: 0.625rem 0.75rem;
  color: var(--text-secondary);
  vertical-align: middle;
}

.routine-name {
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
}

.name-text {
  font-weight: 600;
  color: var(--text-primary);
}

.name-desc {
  font-size: var(--text-xs);
  color: var(--text-muted);
}

.status-badge {
  display: inline-block;
  padding: 0.125rem 0.5rem;
  font-size: var(--text-xs);
  font-weight: 600;
  border-radius: 999px;
  background: var(--bg-muted, var(--routines-badge-neutral-bg));
  color: var(--text-secondary);
}

.status-active {
  background: var(--color-success-subtle, var(--routines-success-bg));
  color: var(--color-success-text, var(--routines-success-text));
}

.status-paused {
  background: var(--color-warning-subtle, var(--routines-warning-bg));
  color: var(--color-warning-text, var(--routines-warning-text));
}

.status-archived {
  background: var(--bg-muted, var(--routines-status-archived-bg));
  color: var(--text-muted);
}

.routine-actions {
  display: flex;
  gap: 0.375rem;
  flex-wrap: wrap;
}

.modal-body {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: 0.8125rem;
  font-weight: 600;
  color: var(--text-secondary);
}

.field input,
.field select {
  padding: 0.4375rem 0.5rem;
  font-size: var(--text-sm);
  font-weight: 400;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-default);
  background: var(--bg-input);
  color: var(--text-primary);
}

.field-hint {
  font-weight: 400;
  font-size: var(--text-xs);
  color: var(--text-muted);
}

.modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: 0.5rem;
  margin-top: 0.5rem;
}

.run-list {
  padding: 0.75rem 1.25rem;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  overflow-y: auto;
}

.run-item {
  display: flex;
  align-items: center;
  gap: 0.625rem;
  padding: 0.5rem 0;
  border-bottom: 1px solid var(--border-subtle);
  font-size: 0.8125rem;
}

.run-date {
  color: var(--text-secondary);
}

.run-duration,
.run-wi {
  color: var(--text-muted);
  font-size: var(--text-xs);
}

.status-run-succeeded,
.status-run-completed {
  background: var(--color-success-subtle, var(--routines-success-bg));
  color: var(--color-success-text, var(--routines-success-text));
}

.status-run-failed {
  background: var(--bad-bg);
  color: var(--bad-fg);
}

.status-run-running {
  background: var(--color-info-subtle, var(--routines-info-bg));
  color: var(--color-info-text, var(--routines-info-text));
}

.status-run-queued {
  background: var(--bg-muted, var(--routines-badge-neutral-bg));
  color: var(--text-secondary);
}
</style>
