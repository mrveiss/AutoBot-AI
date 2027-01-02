<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<template>
  <div class="heartbeat-monitor">
    <div class="monitor-header">
      <h2 class="view-title">{{ $t('llc.heartbeat.title') }}</h2>
      <span class="refresh-note">{{ $t('llc.heartbeat.autoRefresh') }}</span>
    </div>

    <div v-if="isLoading && agents.length === 0" class="state-msg">{{ $t('llc.heartbeat.loadingAgents') }}</div>
    <div v-else-if="heartbeatAgents.length === 0" class="state-msg">{{ $t('llc.heartbeat.noAgents') }}</div>

    <div v-else class="agent-grid-wrapper">
      <table class="agent-grid">
        <thead>
          <tr>
            <th>{{ $t('llc.heartbeat.colAgent') }}</th>
            <th>{{ $t('llc.heartbeat.colAdapter') }}</th>
            <th>{{ $t('llc.heartbeat.colLastHeartbeat') }}</th>
            <th>{{ $t('llc.heartbeat.colStatus') }}</th>
            <th>{{ $t('llc.heartbeat.colRunDuration') }}</th>
            <th>{{ $t('llc.heartbeat.colAction') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="agent in heartbeatAgents"
            :key="agent.id"
            class="agent-row"
            @click="openHistory(agent)"
          >
            <td class="agent-name">{{ labels.get(agent.id) ?? agent.name }} <AgentRunBadge :agent="agent" /></td>
            <td class="agent-adapter">{{ agent.adapter_type ?? '—' }}</td>
            <td class="agent-hb">{{ formatDate(agent.last_heartbeat_at) }}</td>
            <td>
              <span class="status-dot" :class="`status-${agent.last_run_status ?? 'unknown'}`" />
              <span class="status-label" :class="`status-${agent.last_run_status ?? 'unknown'}`">
                {{ agent.last_run_status ?? $t('llc.heartbeat.statusUnknown') }}
              </span>
            </td>
            <td class="agent-duration">{{ runningFor(agent.current_run_started_at) }}</td>
            <td @click.stop>
              <button
                class="btn-trigger"
                :disabled="triggering.has(agent.id)"
                @click="triggerHeartbeat(agent)"
              >
                {{ triggering.has(agent.id) ? $t('llc.heartbeat.triggering') : $t('llc.heartbeat.triggerNow') }}
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- Run history drawer -->
    <div v-if="selectedAgent" class="drawer-overlay" @click.self="selectedAgent = null">
      <div class="history-drawer">
        <div class="drawer-header">
          <h3>{{ $t('llc.heartbeat.runHistoryTitle', { name: labels.get(selectedAgent.id) ?? selectedAgent.name }) }}</h3>
          <button class="btn-close" @click="selectedAgent = null">✕</button>
        </div>
        <div v-if="historyLoading" class="state-msg">{{ $t('llc.heartbeat.loadingRuns') }}</div>
        <div v-else-if="runHistory.length === 0" class="state-msg">{{ $t('llc.heartbeat.noRuns') }}</div>
        <div v-else class="run-list">
          <div v-for="run in runHistory" :key="run.id" class="run-item">
            <div class="run-meta">
              <span class="status-dot" :class="`status-${run.status}`" />
              <span class="run-status" :class="`status-${run.status}`">{{ run.status }}</span>
              <span class="run-date">{{ formatDate(run.started_at) }}</span>
              <span v-if="run.finished_at" class="run-duration">
                {{ computeDuration(run.started_at, run.finished_at) }}
              </span>
            </div>
            <div v-if="run.error" class="run-reason" :class="`reason-${run.status}`">
              <span class="reason-label">
                {{
                  run.status === 'skipped'
                    ? $t('llc.heartbeat.skipReasonLabel')
                    : $t('llc.heartbeat.errorLabel')
                }}
              </span>
              <span class="reason-text">{{ run.error }}</span>
            </div>
            <div class="run-actions">
              <button class="toggle-payload" @click="toggleRun(run.id)">
                {{ expandedRuns.has(run.id) ? $t('llc.heartbeat.hideContext') : $t('llc.heartbeat.showContext') }}
              </button>
              <button
                class="btn-replay"
                :disabled="replayingRuns.has(run.id)"
                @click="triggerReplay(run)"
              >
                {{ replayingRuns.has(run.id) ? $t('llc.heartbeat.replaying') : $t('llc.heartbeat.replay') }}
              </button>
              <button class="btn-replay-log" @click="openReplayPanel(run)">
                {{ $t('llc.heartbeat.stepBrowse') }}
              </button>
              <button
                v-if="selectedAgent"
                class="btn-fixture"
                :disabled="downloadingFixture.has(run.id)"
                @click="downloadFixture(run)"
              >{{ downloadingFixture.has(run.id) ? $t('llc.heartbeat.exporting') : $t('llc.heartbeat.exportFixture') }}</button>
            </div>
            <pre v-if="expandedRuns.has(run.id)" class="run-context">{{ formatJson(run.context_snapshot) }}</pre>
          </div>
        </div>
      </div>
    </div>

    <!-- Replay step-browser panel -->
    <div v-if="replayPanelRun && selectedAgent" class="drawer-overlay" @click.self="replayPanelRun = null">
      <div class="history-drawer replay-panel">
        <div class="drawer-header">
          <h3>{{ $t('llc.heartbeat.replayLogTitle', { id: replayPanelRun.id.slice(0, 8) }) }}</h3>
          <div class="header-actions">
            <label class="redact-label">
              <input v-model="redactPii" type="checkbox" />
              {{ $t('llc.heartbeat.redactPii') }}
            </label>
            <button class="btn-close" @click="replayPanelRun = null">✕</button>
          </div>
        </div>
        <div v-if="replayLogLoading" class="state-msg">{{ $t('llc.heartbeat.loadingReplayLog') }}</div>
        <div v-else-if="!replayLog" class="state-msg">{{ $t('llc.heartbeat.noReplayLog') }}</div>
        <div v-else class="replay-body">
          <div class="replay-meta">
            <span class="meta-item">{{ $t('llc.heartbeat.metaStatusLabel') }} <strong>{{ replayLog.final_status ?? '—' }}</strong></span>
            <span class="meta-item">{{ $t('llc.heartbeat.metaEventsLabel') }} <strong>{{ (replayLog.recorded_events ?? []).length }}</strong></span>
            <span v-if="replayLog.replay_of_run_id" class="meta-item">
              {{ $t('llc.heartbeat.metaReplayOfLabel') }} <code>{{ replayLog.replay_of_run_id.slice(0, 8) }}</code>
            </span>
          </div>

          <!-- Event timeline step-browser -->
          <div v-if="(replayLog.recorded_events ?? []).length > 0" class="event-browser">
            <div class="event-nav">
              <button :disabled="eventIdx === 0" @click="eventIdx = Math.max(0, eventIdx - 1)">{{ $t('llc.heartbeat.prev') }}</button>
              <span>{{ eventIdx + 1 }} / {{ replayLog.recorded_events!.length }}</span>
              <button :disabled="eventIdx >= (replayLog.recorded_events!.length - 1)" @click="eventIdx = Math.min(replayLog.recorded_events!.length - 1, eventIdx + 1)">{{ $t('llc.heartbeat.next') }}</button>
            </div>
            <pre class="event-detail">{{ formatJson(replayLog.recorded_events![eventIdx]) }}</pre>
          </div>

          <!-- Output diff section (shown when a replay run exists) -->
          <div v-if="replayDiff" class="diff-section">
            <h4 class="diff-title">{{ $t('llc.heartbeat.outputDiffTitle') }}</h4>
            <pre class="diff-content" :class="{ 'diff-identical': replayDiff.identical }">{{ replayDiff.identical ? $t('llc.heartbeat.outputsIdentical') : replayDiff.diff }}</pre>
          </div>

          <!-- Output text -->
          <div v-if="replayLog.output_text" class="output-section">
            <h4 class="output-title">{{ $t('llc.heartbeat.capturedOutput') }}</h4>
            <pre class="run-context">{{ replayLog.output_text }}</pre>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { saveBlob } from '@autobot/ui'
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { useApiClient } from '@/plugins/api'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { getApiBase } from '@/config/ssot-config'
import { createLogger } from '@/utils/debugUtils'
import { formatDuration as fmtDuration, createDateFormatter, DEFAULT_DATE_TIME_INTL } from '@/utils/formatHelpers'
import { useI18n } from 'vue-i18n'
import AgentRunBadge from '@/components/llc/AgentRunBadge.vue'
import { agentLabelMap, type LabelledAgent } from '@/composables/llc/agentLabels'

const props = defineProps<{ companyId?: string }>()
const companyId = computed(() => props.companyId ?? '')

const logger = createLogger('HeartbeatMonitor')
const api = useApiClient()
const { t } = useI18n()

interface Agent extends LabelledAgent {
  heartbeat_enabled: boolean
  last_heartbeat_at?: string
  last_run_status?: string
  current_run_started_at?: string
}

interface AgentRun {
  id: string
  status: string
  /** Skip reason for SKIPPED runs, failure text for FAILED ones (#12681). */
  error?: string | null
  started_at: string
  finished_at?: string
  completed_at?: string
  context_snapshot?: Record<string, unknown>
}

interface ReplayLog {
  id: string
  run_id: string | null
  replay_of_run_id: string | null
  agent_id: string
  inputs_snapshot: Record<string, unknown> | null
  agent_snapshot: Record<string, unknown> | null
  recorded_events: Record<string, unknown>[] | null
  output_text: string | null
  final_status: string | null
  created_at: string | null
}

interface RunDiff {
  run_id_a: string
  run_id_b: string
  diff: string
  identical: boolean
}

const agents = ref<Agent[]>([])
const isLoading = ref(false)
const triggering = ref<Set<string>>(new Set())
const selectedAgent = ref<Agent | null>(null)
const runHistory = ref<AgentRun[]>([])
const historyLoading = ref(false)
const expandedRuns = ref<Set<string>>(new Set())

// Replay state
const replayingRuns = ref<Set<string>>(new Set())
const replayPanelRun = ref<AgentRun | null>(null)
const replayLog = ref<ReplayLog | null>(null)
const replayLogLoading = ref(false)
const replayDiff = ref<RunDiff | null>(null)
const redactPii = ref(false)
const eventIdx = ref(0)
const downloadingFixture = ref<Set<string>>(new Set())

const heartbeatAgents = computed(() => agents.value.filter(a => a.heartbeat_enabled))
const labels = computed(() => agentLabelMap(agents.value))

const formatDate = createDateFormatter({ intl: DEFAULT_DATE_TIME_INTL, emptyText: '—', invalidText: '—' })

function runningFor(startedAt?: string) {
  return startedAt ? fmtDuration(startedAt, null) : '—'
}

function computeDuration(start: string, end: string) {
  return fmtDuration(start, end)
}

function formatJson(data?: Record<string, unknown>) {
  if (!data) return t('llc.heartbeat.emptyContext')
  try {
    return JSON.stringify(data, null, 2)
  } catch {
    return String(data)
  }
}

function toggleRun(id: string) {
  const next = new Set(expandedRuns.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedRuns.value = next
}

async function triggerReplay(run: AgentRun) {
  if (!selectedAgent.value) return
  const next = new Set(replayingRuns.value)
  next.add(run.id)
  replayingRuns.value = next
  try {
    const result = await api.post<{ new_run_id: string; status: string }>(
      `/api/llc/agents/${selectedAgent.value.id}/runs/${run.id}/replay`,
      {},
    )
    logger.info('Replay triggered, new run:', result.new_run_id)
    await openHistory(selectedAgent.value)
  } catch (err) {
    logger.error('Replay trigger failed', err)
  } finally {
    const s = new Set(replayingRuns.value)
    s.delete(run.id)
    replayingRuns.value = s
  }
}

async function fetchReplayLog(agentId: string, run: AgentRun): Promise<void> {
  replayLogLoading.value = true
  try {
    // Literal `?` kept outside the interpolation so the company-os-wiring-audit
    // job can strip the query string and match the route path.
    const url = `/api/llc/agents/${agentId}/runs/${run.id}/replay-log?redact_pii=${redactPii.value}`
    replayLog.value = await api.get<ReplayLog>(url)
  } catch (err) {
    logger.error('Failed to load replay log', err)
    replayLog.value = null
  } finally {
    replayLogLoading.value = false
  }
}

async function fetchReplayDiff(agentId: string, run: AgentRun): Promise<void> {
  const replayOfId = (replayLog.value as ReplayLog | null)?.replay_of_run_id
  if (!replayOfId) return
  try {
    const url = `/api/llc/agents/${agentId}/runs/${replayOfId}/diff/${run.id}`
    replayDiff.value = await api.get<RunDiff>(url)
  } catch (err) {
    logger.error('Failed to load replay diff', err)
    replayDiff.value = null
  }
}

async function openReplayPanel(run: AgentRun) {
  if (!selectedAgent.value) return
  replayPanelRun.value = run
  replayLog.value = null
  replayDiff.value = null
  eventIdx.value = 0
  const agentId = selectedAgent.value.id
  await fetchReplayLog(agentId, run)
  // M2: fetch diff when this run is itself a replay (has replay_of_run_id).
  const currentLog = replayLog.value as ReplayLog | null
  if (currentLog?.replay_of_run_id) {
    await fetchReplayDiff(agentId, run)
  }
}

// L4: re-fetch replay log when redactPii toggles while panel is open.
watch(redactPii, async () => {
  if (replayPanelRun.value && selectedAgent.value) {
    await fetchReplayLog(selectedAgent.value.id, replayPanelRun.value)
  }
})

// M1: download fixture via authenticated fetch → blob (no bare <a href> 401).
async function downloadFixture(run: AgentRun) {
  if (!selectedAgent.value) return
  const next = new Set(downloadingFixture.value)
  next.add(run.id)
  downloadingFixture.value = next
  try {
    const url = `${getApiBase()}/llc/agents/${selectedAgent.value.id}/runs/${run.id}/fixture`
    const res = await fetchWithAuth(url)
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`)
    saveBlob(await res.blob(), `fixture_${run.id.slice(0, 8)}.json`)
  } catch (err) {
    logger.error('Fixture export failed', err)
  } finally {
    const s = new Set(downloadingFixture.value)
    s.delete(run.id)
    downloadingFixture.value = s
  }
}

async function fetchAgents() {
  isLoading.value = true
  try {
    // company_id passed as a query param; backend defaults to the caller's
    // org when omitted (companyId is always present via the :companyId route).
    const data = await api.get<Agent[] | { items: Agent[] }>(
      `/api/llc/agents?company_id=${companyId.value}`,
    )
    agents.value = Array.isArray(data) ? data : (data as { items: Agent[] }).items ?? []
  } catch (err) {
    logger.error('Failed to fetch agents', err)
  } finally {
    isLoading.value = false
  }
}

async function triggerHeartbeat(agent: Agent) {
  const next = new Set(triggering.value)
  next.add(agent.id)
  triggering.value = next
  try {
    await api.post<{ run_id: string; status: string }>(`/api/llc/agents/${agent.id}/heartbeat/trigger`, {})
    await fetchAgents()
  } catch (err) {
    logger.error('Heartbeat trigger failed', err)
  } finally {
    const s = new Set(triggering.value)
    s.delete(agent.id)
    triggering.value = s
  }
}

async function openHistory(agent: Agent) {
  selectedAgent.value = agent
  expandedRuns.value = new Set()
  historyLoading.value = true
  try {
    const data = await api.get<AgentRun[] | { items: AgentRun[] }>(`/api/llc/agents/${agent.id}/runs`)
    runHistory.value = Array.isArray(data) ? data : (data as { items: AgentRun[] }).items ?? []
  } catch (err) {
    logger.error('Failed to fetch run history', err)
    runHistory.value = []
  } finally {
    historyLoading.value = false
  }
}

let refreshInterval: ReturnType<typeof setInterval> | null = null

onMounted(() => {
  fetchAgents()
  refreshInterval = setInterval(fetchAgents, 15_000)
})

onUnmounted(() => {
  if (refreshInterval !== null) clearInterval(refreshInterval)
})
</script>

<style scoped>
.heartbeat-monitor {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 1.5rem;
  gap: 1rem;
  background: var(--bg-primary);
  color: var(--text-primary);
}

.monitor-header {
  display: flex;
  align-items: baseline;
  gap: 1rem;
}

.view-title {
  font-size: var(--text-2xl);
  font-weight: 600;
  margin: 0;
}

.refresh-note {
  font-size: 0.8rem;
  color: var(--text-secondary);
}

.state-msg {
  text-align: center;
  padding: 3rem;
  color: var(--text-secondary);
}

.agent-grid-wrapper {
  overflow: auto;
  border: 1px solid var(--border-default);
  border-radius: 0.5rem;
  flex: 1;
}

.agent-grid {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--text-sm);
}

.agent-grid th {
  padding: 0.625rem 0.75rem;
  text-align: left;
  font-weight: 600;
  background: var(--bg-elevated);
  border-bottom: 1px solid var(--border-default);
  white-space: nowrap;
}

.agent-row {
  border-bottom: 1px solid var(--border-default);
  cursor: pointer;
  transition: background 0.1s;
}

.agent-row:hover {
  background: var(--bg-hover);
}

.agent-grid td {
  padding: 0.625rem 0.75rem;
}

.agent-name {
  font-weight: 500;
}

.status-dot {
  display: inline-block;
  width: 0.5rem;
  height: 0.5rem;
  border-radius: 50%;
  margin-right: 0.375rem;
  vertical-align: middle;
}

.status-label {
  font-size: 0.8rem;
  font-weight: 500;
  text-transform: capitalize;
}

/* #11457: functional-status colors map to the semantic tokens so they adapt to
   dark/ember instead of being hardcoded light hexes (success/info are themed;
   error resolves via the ember alias). #11976: dead hex fallbacks dropped —
   every token is defined in design-tokens.css, so the fallbacks never applied. */
/* One rule per LLCRunStatus value. `succeeded` and `timed_out` are on rows written
   before the vocabulary was settled (#14772); nothing writes them any more. */
.status-completed, .status-succeeded { color: var(--ok-fg); }
.status-completed.status-dot, .status-succeeded.status-dot { background: var(--color-success); }
.status-running { color: var(--info-fg); }
.status-running.status-dot { background: var(--color-info); }
.status-queued { color: var(--warn-fg); }
.status-queued.status-dot { background: var(--color-warning); }
.status-failed, .status-timeout, .status-timed_out, .status-stalled, .status-interrupted { color: var(--alert-text); }
.status-dot:is(.status-failed, .status-timeout, .status-timed_out, .status-stalled, .status-interrupted) { background: var(--color-error); }
.status-skipped, .status-rate_limited, .status-quota_exhausted { color: var(--warn-fg); }
.status-dot:is(.status-skipped, .status-rate_limited, .status-quota_exhausted) { background: var(--color-warning); }
.status-unknown, .status-cancelled { color: var(--text-secondary); }
.status-unknown.status-dot, .status-cancelled.status-dot { background: var(--border-default); }

.btn-trigger {
  padding: 0.3rem 0.75rem;
  background: var(--color-primary);
  color: var(--text-on-primary);
  border: none;
  border-radius: 0.375rem;
  font-size: 0.8rem;
  cursor: pointer;
  white-space: nowrap;
}

.btn-trigger:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.drawer-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.4);
  z-index: var(--z-50);
  display: flex;
  justify-content: flex-end;
}

.history-drawer {
  width: 480px;
  max-width: 100%;
  height: 100%;
  background: var(--bg-surface);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.drawer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 1rem 1.25rem;
  border-bottom: 1px solid var(--border-default);
}

.drawer-header h3 {
  margin: 0;
  font-size: var(--text-lg);
  font-weight: 600;
}

.btn-close {
  background: none;
  border: none;
  font-size: var(--text-lg);
  cursor: pointer;
  color: var(--text-secondary);
}

.run-list {
  flex: 1;
  overflow-y: auto;
  padding: 1rem;
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.run-item {
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  padding: 0.75rem;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.run-meta {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  font-size: var(--text-sm);
}

.run-reason {
  display: flex;
  align-items: baseline;
  gap: 0.4rem;
  margin-top: 0.25rem;
  font-size: 0.8125rem;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}

.run-reason .reason-label {
  font-weight: 600;
  white-space: nowrap;
}

.run-reason.reason-failed .reason-label {
  color: var(--alert-text);
}

.run-date,
.run-duration {
  font-size: 0.8rem;
  color: var(--text-secondary);
}

.toggle-payload {
  font-size: 0.8rem;
  padding: 0.2rem 0.5rem;
  border: 1px solid var(--border-default);
  border-radius: 0.25rem;
  background: var(--bg-elevated);
  cursor: pointer;
  align-self: flex-start;
}

.run-context {
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  padding: 0.75rem;
  font-size: 0.8rem;
  overflow-x: auto;
  margin: 0;
  white-space: pre-wrap;
  word-break: break-all;
}

.run-actions {
  display: flex;
  gap: 0.375rem;
  flex-wrap: wrap;
  align-items: center;
}

.btn-replay,
.btn-replay-log {
  padding: 0.2rem 0.5rem;
  border: 1px solid var(--border-default);
  border-radius: 0.25rem;
  background: var(--bg-elevated);
  cursor: pointer;
  font-size: 0.8rem;
}

.btn-replay:hover,
.btn-replay-log:hover {
  background: var(--bg-hover);
}

.btn-replay:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.btn-fixture {
  padding: 0.2rem 0.5rem;
  border: 1px solid var(--border-default);
  border-radius: 0.25rem;
  background: var(--bg-elevated);
  font-size: 0.8rem;
  text-decoration: none;
  color: var(--text-primary);
}

.replay-panel {
  width: 560px;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 0.75rem;
}

.redact-label {
  font-size: 0.8rem;
  display: flex;
  align-items: center;
  gap: 0.25rem;
  cursor: pointer;
}

.replay-body {
  flex: 1;
  overflow-y: auto;
  padding: 1rem;
  display: flex;
  flex-direction: column;
  gap: 1rem;
}

.replay-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  font-size: var(--text-sm);
}

.meta-item {
  color: var(--text-secondary);
}

.event-browser {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.event-nav {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  font-size: var(--text-sm);
}

.event-nav button {
  padding: 0.2rem 0.5rem;
  border: 1px solid var(--border-default);
  border-radius: 0.25rem;
  background: var(--bg-elevated);
  cursor: pointer;
  font-size: 0.8rem;
}

.event-nav button:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.event-detail {
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  padding: 0.75rem;
  font-size: 0.8rem;
  overflow-x: auto;
  margin: 0;
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 300px;
  overflow-y: auto;
}

.diff-section,
.output-section {
  display: flex;
  flex-direction: column;
  gap: 0.375rem;
}

.diff-title,
.output-title {
  margin: 0;
  font-size: var(--text-sm);
  font-weight: 600;
}

.diff-content {
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: 0.375rem;
  padding: 0.75rem;
  font-size: var(--text-xs);
  overflow-x: auto;
  margin: 0;
  white-space: pre;
  max-height: 250px;
  overflow-y: auto;
}

.diff-identical {
  color: var(--text-secondary);
}
</style>
