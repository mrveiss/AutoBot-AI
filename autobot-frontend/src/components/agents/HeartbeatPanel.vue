<template>
  <div class="heartbeat-panel">
    <div class="panel-header">
      <h3>Heartbeat Status</h3>
      <div class="agent-selector">
        <label for="agent-id-input">Agent ID</label>
        <input
          id="agent-id-input"
          v-model="agentId"
          type="text"
          placeholder="Enter agent ID"
          @keyup.enter="loadData"
        />
        <button class="btn-load" :disabled="!agentId || loading" @click="loadData">Load</button>
      </div>
    </div>

    <div v-if="error" class="error-banner">{{ error }}</div>

    <template v-if="config">
      <div class="card config-card">
        <div class="card-title">Configuration</div>
        <div class="config-grid">
          <div class="config-row">
            <span class="label">Status</span>
            <span :class="['badge', agentStatusClass(config.status)]">
              {{ config.status }}
            </span>
          </div>
          <template v-if="config.status === 'paused'">
            <div class="config-row">
              <span class="label">Paused By</span>
              <span class="value mono">{{ actorLabel(config.paused_by, config.paused_by_name, $t('agent.systemActor')) }}</span>
            </div>
            <div class="config-row">
              <span class="label">Paused At</span>
              <span class="value">{{ formatTime(config.paused_at) }}</span>
            </div>
            <div class="config-row">
              <span class="label">Reason</span>
              <span class="value">{{ reasonLabel(config.paused_reason) }}</span>
            </div>
          </template>
          <div class="config-row">
            <span class="label">Interval</span>
            <span class="value">{{ config.heartbeat_interval_seconds }}s</span>
          </div>
          <div class="config-row">
            <span class="label">Max Duration</span>
            <span class="value">{{ config.max_run_duration_seconds }}s</span>
          </div>
          <div class="config-row">
            <span class="label">Last Heartbeat</span>
            <span class="value">{{ formatTime(config.last_heartbeat_at) }}</span>
          </div>
          <div class="config-row">
            <span class="label">Current Task</span>
            <span class="value mono">{{ config.current_task_id || '—' }}</span>
          </div>
        </div>
        <div class="config-actions">
          <label
            class="toggle-label"
            :title="config.status === 'paused' ? 'Use Resume to re-enable a paused agent' : config.status === 'terminated' ? 'Terminated agents cannot be re-enabled' : ''"
          >
            <input
              v-model="editEnabled"
              type="checkbox"
              :disabled="config.status === 'paused' || config.status === 'terminated'"
            />
            Enable heartbeat
          </label>
          <div class="interval-input">
            <label>Interval (s)</label>
            <input v-model.number="editInterval" type="number" min="10" />
          </div>
          <div class="interval-input">
            <label>Max Duration (s)</label>
            <input v-model.number="editMaxDuration" type="number" min="10" />
          </div>
          <button class="btn-save" :disabled="saving" @click="saveConfig">
            {{ saving ? 'Saving…' : 'Save' }}
          </button>
          <button class="btn-trigger" :disabled="triggering" @click="triggerManual">
            {{ triggering ? 'Triggering…' : 'Run Now' }}
          </button>
          <button
            v-if="config.status === 'active'"
            class="btn-pause"
            :disabled="pausing"
            @click="pauseAgent"
          >
            {{ pausing ? 'Pausing…' : 'Pause' }}
          </button>
          <button
            v-if="config.status === 'paused'"
            class="btn-resume"
            :disabled="resuming"
            @click="resumeAgent"
          >
            {{ resuming ? 'Resuming…' : 'Resume' }}
          </button>
        </div>
      </div>

      <div class="card">
        <div class="card-title">
          Wakeup Queue
          <span class="count-badge">{{ pendingWakeups.length }}</span>
          <button class="btn-sm btn-queue" :disabled="queueing" @click="queueWakeup">
            + Queue Wakeup
          </button>
        </div>
        <div v-if="pendingWakeups.length === 0" class="empty-state">No pending wakeup requests</div>
        <table v-else class="data-table">
          <thead>
            <tr>
              <th>Priority</th>
              <th>Reason</th>
              <th>Created</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="req in pendingWakeups" :key="req.id">
              <td>{{ req.priority }}</td>
              <td>{{ reasonLabel(req.reason) }}</td>
              <td class="mono">{{ formatTime(req.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="card">
        <div class="card-title">Run History</div>
        <div v-if="runs.length === 0" class="empty-state">No runs recorded yet</div>
        <table v-else class="data-table">
          <thead>
            <tr>
              <th>Status</th>
              <th>Trigger</th>
              <th>Started</th>
              <th>Duration</th>
              <th>Tokens</th>
              <th>Cost</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="run in runs"
              :key="run.id"
              class="run-row"
              @click="toggleEvents(run.id)"
            >
              <td>
                <span :class="['badge', statusClass(run.status)]">{{ run.status }}</span>
              </td>
              <td class="mono">{{ run.trigger }}</td>
              <td class="mono">{{ formatTime(run.started_at) }}</td>
              <td class="mono">{{ duration(run) }}</td>
              <td class="mono">{{ run.tokens_used ?? '—' }}</td>
              <td class="mono">
                {{ run.cost_usd != null ? '$' + run.cost_usd.toFixed(4) : '—' }}
              </td>
              <td class="chevron">{{ isRunExpanded(run.id) ? '▲' : '▼' }}</td>
            </tr>
            <tr v-if="expandedRun" class="events-row">
              <td colspan="7">
                <div class="events-container">
                  <div v-if="expandedRun.error_message" class="error-message">
                    {{ expandedRun.error_message }}
                  </div>
                  <div v-if="expandedRun.events.length === 0" class="empty-state">No events</div>
                  <div v-for="ev in expandedRun.events" :key="ev.id" class="event-row">
                    <span class="event-time mono">{{ ev.occurred_at.slice(11, 19) }}</span>
                    <span class="event-type">{{ ev.event_type }}</span>
                    <span v-if="ev.message" class="event-msg">{{ ev.message }}</span>
                  </div>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { httpErrorText, isHttpError } from '@autobot/ui'

import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { useEventBus } from '@/composables/useEventBus'
import { useExpansion } from '@/composables/useExpansion'
import type { LiveEvent } from '@/services/LiveEventService'
import { createDateFormatter } from '@/utils/formatHelpers'
import { actorLabel } from '@/utils/displayName'
import { MANUAL_PAUSE_BODY, MANUAL_WAKEUP_BODY, useHeartbeatReasons } from '@/composables/useHeartbeatReasons'
const logger = createLogger('HeartbeatPanel')
const { t } = useI18n()
const { reasonLabel } = useHeartbeatReasons()
const { subscribe, unsubscribe } = useEventBus()
interface HeartbeatConfig {
  agent_id: string
  heartbeat_enabled: boolean
  status: string
  paused_reason: string | null
  paused_at: string | null
  paused_by: string | null
  paused_by_name?: string | null
  heartbeat_interval_seconds: number
  max_run_duration_seconds: number
  current_task_id: string | null
  last_heartbeat_at: string | null
  session_params: Record<string, unknown> | null
  extra: Record<string, unknown> | null
  created_at: string | null
  updated_at: string | null
}

interface RunEvent {
  id: string
  event_type: string
  message: string | null
  payload: Record<string, unknown> | null
  occurred_at: string
}

interface HeartbeatRun {
  id: string
  agent_id: string
  status: string
  trigger: string
  wakeup_context: Record<string, unknown> | null
  started_at: string | null
  finished_at: string | null
  tokens_used: number | null
  cost_usd: number | null
  model: string | null
  provider: string | null
  error_message: string | null
  created_at: string | null
  events: RunEvent[]
}

interface WakeupRequest {
  id: string
  agent_id: string
  priority: number
  context: Record<string, unknown> | null
  reason: string | null
  consumed: boolean
  consumed_at: string | null
  created_at: string | null
}

const agentId = ref('')
const loading = ref(false)
const saving = ref(false)
const triggering = ref(false)
const queueing = ref(false)
const pausing = ref(false)
const resuming = ref(false)
const error = ref<string | null>(null)
const config = ref<HeartbeatConfig | null>(null)
const runs = ref<HeartbeatRun[]>([])
const pendingWakeups = ref<WakeupRequest[]>([])
const editEnabled = ref(false)
const editInterval = ref(300)
const editMaxDuration = ref(600)
const { isExpanded: isRunExpanded, expand: expandRun, collapseAll: collapseAllRuns } = useExpansion<string>()
const expandedRun = computed(() => runs.value.find((r) => isRunExpanded(r.id)) ?? null)

// ── Live event subscription ───────────────────────────────────────────────────

let _liveUnsub: (() => void) | null = null

function _onLiveEvent(event: LiveEvent): void {
  if (event.event_type === 'heartbeat_run_started') {
    logger.debug('heartbeat_run_started received, refreshing data', { run_id: event.payload.run_id })
    void loadData()
  } else if (event.event_type === 'heartbeat_run_completed') {
    logger.debug('heartbeat_run_completed received, refreshing data', {
      run_id: event.payload.run_id,
      status: event.payload.status,
    })
    void loadData()
  }
}

watch(agentId, (newId: string, oldId: string | undefined) => {
  if (oldId) {
    const oldChannel = `heartbeat:${oldId}`
    if (_liveUnsub) {
      _liveUnsub()
      _liveUnsub = null
    }
    unsubscribe(oldChannel, _onLiveEvent)
  }
  if (newId) {
    _liveUnsub = subscribe(`heartbeat:${newId}`, _onLiveEvent)
    logger.debug('Subscribed to live events for agent', { agentId: newId })
  }
}, { immediate: true })

onUnmounted(() => {
  if (_liveUnsub) {
    _liveUnsub()
    _liveUnsub = null
  }
})

// ─────────────────────────────────────────────────────────────────────────────

const API_BASE = '/api/heartbeat'
const FAILURE_KEYS: Record<number, string> = {
  403: 'forbidden',
  404: 'notFound',
  409: 'conflict',
  422: 'invalid',
}

// Base URL, auth and the typed HttpError (status + the server's `detail`) come from the canonical apiClient (#12363, #22186).
function url(path: string): string {
  return `${API_BASE}/${agentId.value}${path}`
}

/** What the user reads for a failed call: the server's own `detail`, else a message keyed by the status. */
function failureText(err: unknown): string {
  const status = isHttpError(err) ? err.status : 0
  const key = FAILURE_KEYS[status] ?? 'generic'
  const fallback = t(`agent.heartbeatErrors.${key}`)
  // A FastAPI 422 sends `detail` as an array of validation errors; that is not text to show a user.
  if (isHttpError(err) && typeof err.details?.detail !== 'string' && err.details?.detail != null) return fallback
  return httpErrorText(err, fallback)
}

async function loadData(): Promise<void> {
  if (!agentId.value) return
  loading.value = true
  error.value = null
  try {
    const [cfgRes, runsRes, wakeupsRes] = await Promise.all([
      apiClient.get(url('/config')),
      apiClient.get(url('/runs?limit=20')),
      apiClient.get(url('/wakeup')),
    ])
    config.value = cfgRes as HeartbeatConfig
    runs.value = runsRes as HeartbeatRun[]
    pendingWakeups.value = wakeupsRes as WakeupRequest[]
    editEnabled.value = config.value.heartbeat_enabled
    editInterval.value = config.value.heartbeat_interval_seconds
    editMaxDuration.value = config.value.max_run_duration_seconds
  } catch (err) {
    error.value = failureText(err)
    logger.error('Failed to load heartbeat data', err)
  } finally {
    loading.value = false
  }
}

async function saveConfig(): Promise<void> {
  if (!agentId.value) return
  saving.value = true
  error.value = null
  try {
    const updated = await apiClient.put(url('/config'), {
      heartbeat_enabled: editEnabled.value,
      heartbeat_interval_seconds: editInterval.value,
      max_run_duration_seconds: editMaxDuration.value,
    })
    config.value = updated as HeartbeatConfig
  } catch (err) {
    error.value = failureText(err)
  } finally {
    saving.value = false
  }
}

async function triggerManual(): Promise<void> {
  if (!agentId.value) return
  triggering.value = true
  error.value = null
  try {
    await apiClient.post(url('/trigger'))
    // Refresh will happen automatically via heartbeat_run_started live event;
    // load immediately to reflect the queued status while we wait.
    void loadData()
  } catch (err) {
    error.value = failureText(err)
  } finally {
    triggering.value = false
  }
}

async function queueWakeup(): Promise<void> {
  if (!agentId.value) return
  queueing.value = true
  error.value = null
  try {
    await apiClient.post(url('/wakeup'), MANUAL_WAKEUP_BODY)
    const wakeupsRes = await apiClient.get(url('/wakeup'))
    pendingWakeups.value = wakeupsRes as WakeupRequest[]
  } catch (err) {
    error.value = failureText(err)
  } finally {
    queueing.value = false
  }
}

async function pauseAgent(): Promise<void> {
  if (!agentId.value) return
  pausing.value = true
  error.value = null
  try {
    const updated = await apiClient.post(url('/pause'), MANUAL_PAUSE_BODY)
    config.value = updated as HeartbeatConfig
  } catch (err) {
    error.value = failureText(err)
  } finally {
    pausing.value = false
  }
}

async function resumeAgent(): Promise<void> {
  if (!agentId.value) return
  resuming.value = true
  error.value = null
  try {
    const updated = await apiClient.post(url('/resume'))
    config.value = updated as HeartbeatConfig
  } catch (err) {
    error.value = failureText(err)
  } finally {
    resuming.value = false
  }
}

function agentStatusClass(status: string): string {
  const map: Record<string, string> = {
    active: 'badge-green',
    disabled: 'badge-gray',
    paused: 'badge-orange',
    terminated: 'badge-red',
  }
  return map[status] ?? 'badge-gray'
}

function toggleEvents(runId: string): void {
  const wasExpanded = isRunExpanded(runId)
  collapseAllRuns()
  if (!wasExpanded) expandRun(runId)
}

const formatTime = createDateFormatter({ emptyText: '—' })

function duration(run: HeartbeatRun): string {
  if (!run.started_at || !run.finished_at) return '—'
  const ms = new Date(run.finished_at).getTime() - new Date(run.started_at).getTime()
  return `${(ms / 1000).toFixed(1)}s`
}

function statusClass(status: string): string {
  const map: Record<string, string> = {
    queued: 'badge-blue',
    running: 'badge-yellow',
    completed: 'badge-green',
    failed: 'badge-red',
    timed_out: 'badge-orange',
    cancelled: 'badge-gray',
  }
  return map[status] ?? 'badge-gray'
}
</script>

<style scoped>
.heartbeat-panel {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
  font-size: var(--text-sm);
  color: var(--text-primary);
}
.panel-header {
  display: flex;
  align-items: center;
  gap: var(--spacing-4);
  flex-wrap: wrap;
}
.panel-header h3 {
  margin: var(--spacing-0);
  font-size: var(--text-base);
  font-weight: 600;
}
.agent-selector {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}
.agent-selector label {
  color: var(--text-secondary);
}
.agent-selector input {
  background: var(--bg-input);
  border: 1px solid var(--border, var(--hbpanel-border));
  border-radius: var(--radius-default);
  color: inherit;
  padding: var(--spacing-1) var(--spacing-2);
  width: 200px;
}
.error-banner {
  background: rgba(239, 68, 68, 0.15);
  border: 1px solid rgba(239, 68, 68, 0.4);
  border-radius: var(--radius-md);
  color: var(--hbpanel-error-text);
  padding: var(--spacing-2) var(--spacing-3);
}
.card {
  background: var(--bg-card);
  border: 1px solid var(--border, var(--hbpanel-border));
  border-radius: var(--radius-lg);
  padding: var(--spacing-4);
}
.card-title {
  font-weight: 600;
  margin-bottom: var(--spacing-3);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}
.config-grid {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-micro-5);
  margin-bottom: var(--spacing-4);
}
.config-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
}
.config-row .label {
  width: 130px;
  color: var(--text-secondary);
  flex-shrink: 0;
}
.mono {
  font-family: monospace;
}
.config-actions {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  flex-wrap: wrap;
  border-top: 1px solid var(--border, var(--hbpanel-border));
  padding-top: var(--spacing-3);
}
.toggle-label {
  display: flex;
  align-items: center;
  gap: var(--spacing-micro-5);
  cursor: pointer;
}
.interval-input {
  display: flex;
  align-items: center;
  gap: var(--spacing-micro-5);
}
.interval-input label {
  color: var(--text-secondary);
  white-space: nowrap;
}
.interval-input input {
  width: 70px;
  background: var(--bg-input);
  border: 1px solid var(--border, var(--hbpanel-border));
  border-radius: var(--radius-default);
  color: inherit;
  padding: var(--spacing-micro-3) var(--spacing-micro-5);
}
.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8rem;
}
.data-table th {
  text-align: left;
  color: var(--text-secondary);
  padding: var(--spacing-micro-4) var(--spacing-2);
  border-bottom: 1px solid var(--border, var(--hbpanel-border));
}
.data-table td {
  padding: 0.35rem var(--spacing-2);
  border-bottom: 1px solid rgba(51, 65, 85, 0.4);
}
.run-row {
  cursor: pointer;
}
.run-row:hover td {
  background: rgba(255, 255, 255, 0.03);
}
.chevron {
  text-align: right;
  color: var(--text-secondary);
}
.events-row td {
  background: var(--bg-input);
  padding: var(--spacing-0);
}
.events-container {
  padding: var(--spacing-2) var(--spacing-3);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
}
.error-message {
  color: var(--hbpanel-error-text);
  margin-bottom: var(--spacing-2);
}
.event-row {
  display: flex;
  gap: var(--spacing-2);
  align-items: baseline;
}
.event-time {
  color: var(--text-secondary);
  flex-shrink: 0;
}
.event-type {
  font-weight: 600;
  color: var(--color-info);
  flex-shrink: 0;
}
.event-msg {
  color: var(--text-primary);
}
.empty-state {
  color: var(--text-secondary);
  font-style: italic;
  padding: var(--spacing-2) var(--spacing-0);
}
.count-badge {
  background: var(--bg-input);
  border-radius: var(--radius-xl);
  font-size: var(--text-xs);
  padding: 0.1rem var(--spacing-micro-5);
}
button {
  background: var(--bg-btn, var(--hbpanel-btn-bg));
  border: 1px solid var(--border, var(--hbpanel-btn-border));
  border-radius: var(--radius-default);
  color: inherit;
  cursor: pointer;
  font-size: 0.8rem;
  padding: var(--spacing-micro-4) 0.6rem;
  transition: background var(--duration-150);
}
button:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}
button:not(:disabled):hover {
  background: var(--bg-btn-hover, var(--hbpanel-btn-hover-bg));
}
.btn-load,
.btn-save {
  background: var(--color-primary);
  border-color: var(--color-primary);
}
.btn-load:not(:disabled):hover,
.btn-save:not(:disabled):hover {
  filter: brightness(0.9);
}
.btn-trigger {
  background: var(--color-success);
  border-color: var(--color-success);
}
.btn-trigger:not(:disabled):hover {
  filter: brightness(0.9);
}
.btn-queue {
  background: var(--color-info);
  border-color: var(--color-info);
}
.btn-pause {
  background: rgba(249, 115, 22, 0.25);
  border-color: rgba(249, 115, 22, 0.6);
  color: var(--hbpanel-orange-text);
}
.btn-pause:not(:disabled):hover {
  background: rgba(249, 115, 22, 0.4);
}
.btn-resume {
  background: rgba(16, 185, 129, 0.2);
  border-color: rgba(16, 185, 129, 0.5);
  color: var(--hbpanel-success-text);
}
.btn-resume:not(:disabled):hover {
  background: rgba(16, 185, 129, 0.35);
}
.btn-sm {
  font-size: var(--text-xs);
  padding: 0.15rem 0.45rem;
}
.badge {
  border-radius: var(--radius-default);
  font-size: 0.72rem;
  font-weight: 600;
  padding: 0.1rem 0.45rem;
  text-transform: uppercase;
}
.badge-green { background: rgba(16, 185, 129, 0.2); color: var(--hbpanel-success-text); }
.badge-gray { background: rgba(100, 116, 139, 0.2); color: var(--hbpanel-neutral-text); }
.badge-blue { background: rgba(59, 130, 246, 0.2); color: var(--hbpanel-info-text); }
.badge-yellow { background: rgba(234, 179, 8, 0.2); color: var(--hbpanel-warning-text); }
.badge-red { background: rgba(239, 68, 68, 0.2); color: var(--hbpanel-danger-text); }
.badge-orange { background: rgba(249, 115, 22, 0.2); color: var(--hbpanel-orange-text); }
</style>
