<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * NodeLifecyclePanel - Displays node lifecycle events and update management
 *
 * Features:
 * - Update status section with check/install capabilities
 * - oVirt-style events table with filtering
 * - Severity-based color coding (info, warning, error, critical)
 * - Auto-refresh with polling support
 * - WebSocket integration for real-time updates
 */

import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { BaseButton, PollingPausedAlert, formatDuration, createLogger, createDateFormatter, ownValue, useToast, httpErrorText } from '@autobot/ui'
import { getTimezoneOption } from '@/composables/useTimezone'
import { throwUnlessLoaded, useDashboardPoller } from '@/composables/useDashboardPoller'
import { useSlmApi } from '@/composables/useSlmApi'
import { useFleetStore } from '@/stores/fleet'
import i18n from '@/i18n'
import { getConfig, getSlmApiBase } from '@/config/ssot-config'
import { formatCompactRelativeTime } from '@/utils/dateUtils'

const logger = createLogger('NodeLifecyclePanel')

// Types
type EventType =
  | 'enrollment_started'
  | 'enrollment_completed'
  | 'deployment_started'
  | 'deployment_completed'
  | 'health_check_failed'
  | 'update_applied'
  | 'certificate_renewed'
  | 'status_change'
  | 'maintenance_start'
  | 'maintenance_end'
  | 'connection_test'
  | 'role_change'

type SeverityLevel = import('@/types/slm').NodeEvent['severity']

interface LifecycleEvent {
  id: string
  event_type: EventType | string
  timestamp: string
  message: string
  details?: Record<string, unknown>
  severity: SeverityLevel
  duration_ms?: number
}

interface AvailableUpdate {
  id: string
  version: string
  description: string
  severity: 'low' | 'medium' | 'high' | 'critical'
  size_bytes?: number
  release_date?: string
}

interface UpdatesInfo {
  count: number
  security: number
  updates: AvailableUpdate[]
  /** #11964: same node.code_status the fleet-summary badge reads. */
  codeUpdateAvailable: boolean
}

interface EventFilters {
  event_type?: string
  severity?: string
  limit?: number
  offset?: number
}

// Props
interface Props {
  nodeId: string
  nodeName?: string
  autoRefreshInterval?: number // in milliseconds, default 5000
}

const props = withDefaults(defineProps<Props>(), {
  nodeName: 'Node',
  autoRefreshInterval: 5000,
})

// Emits
const emit = defineEmits<{
  close: []
  updateApplied: [updateIds: string[]]
}>()

const api = useSlmApi()
const fleetStore = useFleetStore()
const { showToast } = useToast()

// State
const events = ref<LifecycleEvent[]>([])
const totalEvents = ref(0)
const isLoading = ref(true)
const loadError = ref(false) // a flag, never the exception text: detail is logged
let fetchSeq = 0 // newest fetchEvents call; an older response landing later is ignored
const isLoadingMore = ref(false)
const currentOperation = ref<string | null>(null)
const lastRefresh = ref<string | null>(null)

// Update state
const availableUpdates = ref<UpdatesInfo | null>(null)
const isCheckingUpdates = ref(false)
const isInstallingUpdates = ref(false)
const updateProgress = ref(0)
const selectedUpdateIds = ref<string[]>([])

// Filter state
const eventTypeFilter = ref<string>('all')
const severityFilter = ref<string>('all')
const autoRefresh = ref(true)

// Pagination
const pageSize = 50
const currentOffset = ref(0)
const hasMore = computed(() => events.value.length < totalEvents.value)

// WebSocket connection
let ws: WebSocket | null = null

// Event type options
const eventTypeOptions = [
  { value: 'all', label: 'All Events' },
  { value: 'enrollment', label: 'Enrollment' },
  { value: 'deployment', label: 'Deployment' },
  { value: 'health', label: 'Health Checks' },
  { value: 'remediation', label: 'Remediation' },
  { value: 'rollback', label: 'Rollback' },
  { value: 'update', label: 'Updates' },
  { value: 'maintenance', label: 'Maintenance' },
  { value: 'certificate', label: 'Certificates' },
]

// Severity options
const severityOptions = [
  { value: 'all', label: 'All Severities' },
  { value: 'info', label: 'Info' },
  { value: 'warning', label: 'Warning' },
  { value: 'error', label: 'Error' },
  { value: 'critical', label: 'Critical' },
]

// Computed
const filteredEvents = computed(() => {
  return events.value.filter((event) => {
    // Event type filter
    if (eventTypeFilter.value !== 'all') {
      const category = getEventCategory(event.event_type)
      if (category !== eventTypeFilter.value) return false
    }

    // Severity filter
    if (severityFilter.value !== 'all') {
      if (event.severity !== severityFilter.value) return false
    }

    return true
  })
})

const updatesSummary = computed(() => {
  if (!availableUpdates.value) return null
  const { count, security, updates, codeUpdateAvailable } = availableUpdates.value
  const critical = updates.filter((u) => u.severity === 'critical').length
  return { count, security, critical, codeUpdateAvailable }
})

// Methods
function getEventCategory(eventType: string): string {
  if (eventType.includes('enrollment')) return 'enrollment'
  if (eventType.includes('deployment')) return 'deployment'
  if (eventType.includes('rollback')) return 'rollback'
  if (eventType.includes('health')) return 'health'
  if (eventType.includes('update')) return 'update'
  if (eventType.includes('maintenance')) return 'maintenance'
  if (eventType.includes('certificate')) return 'certificate'
  if (eventType.includes('remediation')) return 'remediation'
  if (eventType.includes('state_change')) return 'health'
  if (eventType.includes('manual_action')) return 'maintenance'
  return 'other'
}

function getSeverityIcon(severity: SeverityLevel): string {
  const icons: Record<SeverityLevel, string> = {
    info: 'M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z',
    warning:
      'M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z',
    error: 'M10 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2m7-2a9 9 0 11-18 0 9 9 0 0118 0z',
    critical:
      'M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z',
  }
  return ownValue(icons, severity, icons.info)
}

function getSeverityClasses(severity: SeverityLevel): {
  bg: string
  text: string
  icon: string
} {
  const classes: Record<SeverityLevel, { bg: string; text: string; icon: string }> = {
    info: {
      bg: 'bg-autobot-info-bg',
      text: 'text-autobot-text-link',
      icon: 'text-autobot-text-link',
    },
    warning: {
      bg: 'bg-autobot-pill-warn-bg',
      text: 'text-autobot-pill-warn-fg',
      icon: 'text-autobot-warning',
    },
    error: {
      bg: 'bg-autobot-error-bg',
      text: 'text-autobot-error',
      icon: 'text-autobot-error',
    },
    critical: {
      bg: 'bg-autobot-pill-bad-bg',
      text: 'text-autobot-pill-bad-fg',
      icon: 'text-autobot-pill-bad-fg',
    },
  }
  return ownValue(classes, severity, classes.info)
}

function getEventIcon(eventType: string): string {
  const icons: Record<string, string> = {
    enrollment_started:
      'M18 9v3m0 0v3m0-3h3m-3 0h-3m-2-5a4 4 0 11-8 0 4 4 0 018 0zM3 20a6 6 0 0112 0v1H3v-1z',
    enrollment_completed:
      'M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z',
    deployment_started:
      'M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-8l-4-4m0 0L8 8m4-4v12',
    deployment_completed: 'M5 13l4 4L19 7',
    health_check_failed:
      'M4.318 6.318a4.5 4.5 0 000 6.364L12 20.364l7.682-7.682a4.5 4.5 0 00-6.364-6.364L12 7.636l-1.318-1.318a4.5 4.5 0 00-6.364 0z',
    update_applied:
      'M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15',
    certificate_renewed:
      'M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z',
    status_change:
      'M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4',
    maintenance_start: 'M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z',
    maintenance_end: 'M5 13l4 4L19 7',
    connection_test:
      'M13 10V3L4 14h7v7l9-11h-7z',
    role_change:
      'M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4',
  }
  return ownValue(icons, eventType, 'M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z')
}

function formatEventType(eventType: string): string {
  return eventType
    .split('_')
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ')
}



const formatFullTime = createDateFormatter({
  intl: () => ({
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    ...getTimezoneOption(),
  }),
})

const DURATION_OPTIONS = { style: 'msSecondsMinutes' } as const

function formatDetailKey(key: string): string {
  return key
    .split('_')
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ')
}

function getUpdateSeverityClass(severity: string): string {
  const classes: Record<string, string> = {
    low: 'bg-autobot-pill-idle-bg text-autobot-pill-idle-fg',
    medium: 'bg-autobot-pill-info-bg text-autobot-pill-info-fg',
    high: 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg',
    critical: 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg',
  }
  return ownValue(classes, severity, classes.low)
}

// API Methods - wired to real backend endpoints
async function fetchEvents(): Promise<boolean> {
  const seq = ++fetchSeq
  try {
    const filters: EventFilters = { limit: pageSize, offset: 0 }
    // Note: Don't send event_type filter to API - we filter by category client-side
    // The API expects exact event types (e.g., 'deployment_completed') but UI filters
    // by category (e.g., 'deployment'). Client-side filteredEvents handles this.
    if (severityFilter.value !== 'all') {
      filters.severity = severityFilter.value
    }

    const nodeEvents = await api.getNodeEvents(props.nodeId, {
      severity: filters.severity as import('@/types/slm').NodeEvent['severity'] | undefined,
      limit: filters.limit,
      offset: filters.offset,
    })

    if (seq !== fetchSeq) return true // superseded: state not applied, but the result is this read's own (false counts for the poller)
    // Map backend events to local LifecycleEvent type
    events.value = nodeEvents.map((e) => ({
      id: e.id,
      event_type: e.type,
      timestamp: e.timestamp,
      message: e.message,
      details: e.details as Record<string, unknown>,
      severity: e.severity as SeverityLevel,
    }))
    totalEvents.value = events.value.length
    currentOffset.value = events.value.length
    lastRefresh.value = new Date().toISOString()
    loadError.value = false
    return true
  } catch (error) {
    logger.error('Failed to fetch lifecycle events:', error)
    if (seq !== fetchSeq) return false // superseded, but this read failed: the poller still counts it
    // Say the events could not be loaded; never show invented ones (#19270).
    events.value = []
    totalEvents.value = 0
    currentOffset.value = 0
    loadError.value = true
    return false
  } finally {
    if (seq === fetchSeq) isLoading.value = false
  }
}

async function loadMoreEvents(): Promise<void> {
  if (isLoadingMore.value || !hasMore.value) return

  isLoadingMore.value = true
  try {
    const filters: EventFilters = {
      limit: pageSize,
      offset: currentOffset.value,
    }
    // Note: Don't send event_type filter to API - we filter by category client-side
    if (severityFilter.value !== 'all') {
      filters.severity = severityFilter.value
    }

    const nodeEvents = await api.getNodeEvents(props.nodeId, {
      severity: filters.severity as import('@/types/slm').NodeEvent['severity'] | undefined,
      limit: filters.limit,
      offset: filters.offset,
    })

    const mappedEvents = nodeEvents.map((e) => ({
      id: e.id,
      event_type: e.type,
      timestamp: e.timestamp,
      message: e.message,
      details: e.details as Record<string, unknown>,
      severity: e.severity as SeverityLevel,
    }))

    events.value.push(...mappedEvents)
    currentOffset.value += mappedEvents.length
  } catch (error) {
    logger.error('Failed to load more events:', error)
  } finally {
    isLoadingMore.value = false
  }
}

async function checkForUpdates(): Promise<void> {
  isCheckingUpdates.value = true
  try {
    // #11964: fleetStore.checkNodeUpdates() also reconciles the cached
    // fleet-summary badge with this fresh scan, so the two can never
    // disagree after a live check.
    const result = await fleetStore.checkNodeUpdates(props.nodeId)

    // Map backend response to local UpdatesInfo format.
    // Backend field names are update_id/available_version (#11964 fix:
    // these previously read the non-existent u.id/u.version).
    const securityCount = result.updates.filter((u) => u.severity === 'critical' || u.severity === 'high').length
    availableUpdates.value = {
      count: result.total,
      security: securityCount,
      updates: result.updates.map((u) => ({
        id: u.update_id,
        version: u.available_version,
        description: u.description ?? '',
        severity: u.severity as 'low' | 'medium' | 'high' | 'critical',
      })),
      codeUpdateAvailable: result.code_update_available,
    }
  } catch (error) {
    logger.error('Failed to check for updates:', error)
    availableUpdates.value = null // unknown, never "up to date" (#21849)
    showToast(i18n.global.t('fleet.nodeLifecyclePanel.checkFailed', { message: fleetStore.error }), 'error')
  } finally {
    isCheckingUpdates.value = false
  }
}

async function installUpdates(): Promise<void> {
  if (!availableUpdates.value || availableUpdates.value.count === 0) return

  const updateIds =
    selectedUpdateIds.value.length > 0
      ? selectedUpdateIds.value
      : availableUpdates.value.updates.map((u) => u.id)

  isInstallingUpdates.value = true
  updateProgress.value = 0

  try {
    const result = await api.applyUpdates(props.nodeId, updateIds)

    const progressInterval = setInterval(() => {
      updateProgress.value += 10
      if (updateProgress.value >= 100) {
        clearInterval(progressInterval)
        isInstallingUpdates.value = false
        updateProgress.value = 0

        // Remove applied updates from the list
        if (availableUpdates.value) {
          availableUpdates.value.updates = availableUpdates.value.updates.filter(
            (u) => !result.applied_updates.includes(u.id)
          )
          availableUpdates.value.count = availableUpdates.value.updates.length
          availableUpdates.value.security = availableUpdates.value.updates.filter(
            (u) => u.severity === 'critical' || u.severity === 'high'
          ).length
        }

        selectedUpdateIds.value = []
        emit('updateApplied', result.applied_updates)
        fetchEvents() // Refresh events to show update applied

        if (result.failed_updates.length > 0) {
          logger.warn('Some updates failed to apply:', result.failed_updates)
        }
      }
    }, 500)
  } catch (error) {
    logger.error('Failed to install updates:', error)
    showToast(i18n.global.t('fleet.nodeLifecyclePanel.installFailed', { message: httpErrorText(error, i18n.global.t('common.errors.unknown')) }), 'error')
    isInstallingUpdates.value = false
    updateProgress.value = 0
  }
}

function toggleUpdateSelection(updateId: string): void {
  const index = selectedUpdateIds.value.indexOf(updateId)
  if (index === -1) {
    selectedUpdateIds.value.push(updateId)
  } else {
    selectedUpdateIds.value.splice(index, 1)
  }
}

function selectAllUpdates(): void {
  if (!availableUpdates.value) return
  selectedUpdateIds.value = availableUpdates.value.updates.map((u) => u.id)
}

function deselectAllUpdates(): void {
  selectedUpdateIds.value = []
}

// WebSocket connection for real-time node lifecycle events (Issue #813)
function connectWebSocket(): void {
  const config = getConfig()
  const wsUrl = `${config.wsBaseUrl}${getSlmApiBase()}/ws/nodes/${props.nodeId}`

  try {
    ws = new WebSocket(wsUrl)
  } catch (err) {
    logger.debug('WebSocket connection failed, using REST polling:', err)
    return
  }

  ws.onopen = () => {
    logger.info('WebSocket connected for node:', props.nodeId)
  }

  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data)
      if (data.type === 'ping' || data.type === 'connected') return
      handleWebSocketEvent(data)
    } catch (err) {
      logger.error('Failed to parse WebSocket message:', err)
    }
  }

  ws.onclose = () => {
    logger.debug('WebSocket disconnected for node:', props.nodeId)
    ws = null
  }

  ws.onerror = () => {
    logger.debug('WebSocket error, falling back to REST polling')
  }
}

function handleWebSocketEvent(data: Record<string, unknown>): void {
  const eventType = String(data.type || 'unknown')
  const eventData = (data.data || {}) as Record<string, unknown>

  const newEvent: LifecycleEvent = {
    id: `ws-${Date.now()}`,
    event_type: eventType as EventType,
    timestamp: new Date().toISOString(),
    message: String(eventData.message || `${eventType} event received`),
    severity: mapEventSeverity(eventType),
    details: eventData,
  }

  events.value.unshift(newEvent)
  totalEvents.value += 1
}

function mapEventSeverity(eventType: string): SeverityLevel {
  if (eventType.includes('failed') || eventType.includes('error')) return 'error'
  if (eventType.includes('warning') || eventType.includes('degraded')) return 'warning'
  if (eventType.includes('critical')) return 'critical'
  return 'info'
}

// Watch for filter changes
watch([eventTypeFilter, severityFilter], () => {
  currentOffset.value = 0
  fetchEvents()
})

// Watch for auto-refresh changes
watch(autoRefresh, (enabled) => (enabled ? eventsPoller.start('') : eventsPoller.stop()))

// #19482: shared dashboard policy; fetchEvents() is false on a failed read. Retry clears the shown error and restarts it
const eventsPoller = useDashboardPoller(async () => {
  throwUnlessLoaded(await fetchEvents())
}, props.autoRefreshInterval)

const restartEvents = () => {
  loadError.value = false
  isLoading.value = true
  return autoRefresh.value ? eventsPoller.start('') : fetchEvents()
}

// Lifecycle
onMounted(() => {
  restartEvents()
  connectWebSocket()
})

onUnmounted(() => {
  if (ws) {
    ws.close()
  }
})
</script>

<template>
  <div class="flex flex-col h-full">
    <PollingPausedAlert :poller="eventsPoller" :message="$t('common.polling.paused')" :retry-label="$t('common.polling.retry')" @retry="restartEvents" />
    <!-- Operation status indicator (shown when an operation is in progress) -->
    <div v-if="currentOperation" class="flex items-center gap-2 text-sm text-autobot-primary px-4 py-2 border-b border-autobot-border bg-autobot-primary-bg">
      <svg class="w-4 h-4 animate-spin" fill="none" viewBox="0 0 24 24">
        <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
        <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
      </svg>
      <span>{{ currentOperation }}</span>
    </div>

    <!-- Updates Section -->
    <div class="px-4 py-3 bg-autobot-bg-secondary border-b border-autobot-border">
      <div class="flex items-center justify-between">
        <!-- Update Status -->
        <div class="flex items-center gap-3">
          <template v-if="updatesSummary && (updatesSummary.count > 0 || updatesSummary.codeUpdateAvailable)">
            <div class="flex items-center gap-2 text-autobot-pill-warn-fg">
              <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M7 11l5-5m0 0l5 5m-5-5v12" />
              </svg>
              <span v-if="updatesSummary.count > 0" class="font-medium">{{ $t('fleet.nodeLifecyclePanel.value0UpdatePluralAvailable', { value0: updatesSummary.count, plural: updatesSummary.count === 1 ? '' : 's' }) }}</span>
              <span v-if="updatesSummary.codeUpdateAvailable" class="font-medium">{{ $t('fleet.nodeLifecyclePanel.codeUpdateAvailable') }}</span>
            </div>
            <span v-if="updatesSummary.security > 0" class="text-sm text-autobot-error">{{ $t('fleet.nodeLifecyclePanel.value0Security', { value0: updatesSummary.security }) }}</span>
            <span v-if="updatesSummary.critical > 0" class="bg-autobot-pill-bad-bg px-2 rounded-sm w-fit text-sm font-medium text-autobot-pill-bad-fg">{{ $t('fleet.nodeLifecyclePanel.value0Critical', { value0: updatesSummary.critical }) }}</span>
          </template>
          <template v-else-if="availableUpdates">
            <div class="flex items-center gap-2 text-autobot-pill-ok-fg">
              <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
              <span class="font-medium">{{ $t('fleet.nodeLifecyclePanel.systemUpToDate') }}</span>
            </div>
          </template>
          <template v-else>
            <span class="text-sm text-autobot-text-tertiary">{{ $t('fleet.nodeLifecyclePanel.clickCheckForUpdatesToScan') }}</span>
          </template>
        </div>

        <!-- Update Actions -->
        <div class="flex items-center gap-2">
          <button
            @click="checkForUpdates"
            :disabled="isCheckingUpdates"
            class="inline-flex items-center gap-2 px-3 py-1.5 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-md hover:bg-autobot-bg-hover disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            <svg
              :class="['w-4 h-4', isCheckingUpdates ? 'animate-spin' : '']"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                v-if="isCheckingUpdates"
                stroke-linecap="round"
                stroke-linejoin="round"
                stroke-width="2"
                d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"
              />
              <path
                v-else
                stroke-linecap="round"
                stroke-linejoin="round"
                stroke-width="2"
                d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"
              />
            </svg>
            {{ isCheckingUpdates ? $t('fleet.nodeLifecyclePanel.checking') : $t('fleet.nodeLifecyclePanel.checkForUpdates') }}
          </button>

          <button
            v-if="updatesSummary && updatesSummary.count > 0"
            @click="installUpdates"
            :disabled="isInstallingUpdates"
            class="inline-flex items-center gap-2 px-3 py-1.5 text-sm font-medium text-autobot-text-on-primary bg-autobot-primary rounded-md hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            <svg
              :class="['w-4 h-4', isInstallingUpdates ? 'animate-spin' : '']"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                v-if="isInstallingUpdates"
                stroke-linecap="round"
                stroke-linejoin="round"
                stroke-width="2"
                d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"
              />
              <path
                v-else
                stroke-linecap="round"
                stroke-linejoin="round"
                stroke-width="2"
                d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4"
              />
            </svg>
            {{ isInstallingUpdates ? $t('fleet.nodeLifecyclePanel.installing') : $t('fleet.nodeLifecyclePanel.installUpdates') }}
          </button>
        </div>
      </div>

      <!-- Progress Bar -->
      <div v-if="isInstallingUpdates" class="mt-3">
        <div class="flex items-center gap-3">
          <div class="flex-1 bg-autobot-bg-active rounded-full h-2">
            <div
              class="bg-autobot-primary h-2 rounded-full transition-all duration-300"
              :style="{ width: `${updateProgress}%` }"
            ></div>
          </div>
          <span class="text-sm text-autobot-text-secondary w-12 text-right">{{ updateProgress }}%</span>
        </div>
      </div>

      <!-- Available Updates List -->
      <div
        v-if="availableUpdates && availableUpdates.updates.length > 0 && !isInstallingUpdates"
        class="mt-3 space-y-2"
      >
        <div class="flex items-center justify-between text-sm">
          <span class="font-medium text-autobot-text-secondary">{{ $t('fleet.nodeLifecyclePanel.availableUpdates') }}</span>
          <div class="flex gap-2">
            <button
              @click="selectAllUpdates"
              class="text-autobot-primary hover:text-autobot-primary-hover"
            >{{ $t('fleet.nodeLifecyclePanel.selectAll') }}</button>
            <span class="text-autobot-text-tertiary">|</span>
            <button
              @click="deselectAllUpdates"
              class="text-autobot-text-tertiary hover:text-autobot-text-secondary"
            >{{ $t('fleet.nodeLifecyclePanel.clear') }}</button>
          </div>
        </div>
        <div class="space-y-1">
          <label
            v-for="update in availableUpdates.updates"
            :key="update.id"
            class="flex items-center gap-3 p-2 rounded-md hover:bg-autobot-bg-hover cursor-pointer"
          >
            <input
              type="checkbox"
              :checked="selectedUpdateIds.includes(update.id)"
              @change="toggleUpdateSelection(update.id)"
              class="w-4 h-4 text-autobot-primary border-autobot-border-strong rounded-sm focus:ring-autobot-primary"
            />
            <div class="flex-1 min-w-0">
              <div class="flex items-center gap-2">
                <span class="font-medium text-autobot-text-primary">v{{ update.version }}</span>
                <span :class="['px-2 py-0.5 text-xs font-medium rounded-sm', getUpdateSeverityClass(update.severity)]">
                  {{ update.severity }}
                </span>
              </div>
              <p class="text-sm text-autobot-text-secondary truncate">{{ update.description }}</p>
            </div>
          </label>
        </div>
      </div>
    </div>

    <!-- Filter Bar -->
    <div class="flex items-center gap-4 px-4 py-2 bg-autobot-bg-tertiary border-b border-autobot-border">
      <div class="flex items-center gap-2">
        <label class="text-sm text-autobot-text-secondary">{{ $t('fleet.nodeLifecyclePanel.type') }}</label>
        <select
          v-model="eventTypeFilter"
          class="text-sm border-autobot-border-strong rounded-md focus:ring-autobot-primary focus:border-autobot-primary"
        >
          <option v-for="option in eventTypeOptions" :key="option.value" :value="option.value">
            {{ option.label }}
          </option>
        </select>
      </div>

      <div class="flex items-center gap-2">
        <label class="text-sm text-autobot-text-secondary">{{ $t('fleet.nodeLifecyclePanel.severity') }}</label>
        <select
          v-model="severityFilter"
          class="text-sm border-autobot-border-strong rounded-md focus:ring-autobot-primary focus:border-autobot-primary"
        >
          <option v-for="option in severityOptions" :key="option.value" :value="option.value">
            {{ option.label }}
          </option>
        </select>
      </div>

      <div class="ml-auto text-sm text-autobot-text-tertiary">
        <span class="font-medium text-autobot-text-secondary">{{ filteredEvents.length }}</span>{{ $t('fleet.nodeLifecyclePanel.eventPlural', { plural: filteredEvents.length === 1 ? '' : 's' }) }}<span v-if="totalEvents > events.length" class="text-autobot-text-tertiary">{{ $t('fleet.nodeLifecyclePanel.showingCountOfValue1', { count: events.length, value1: totalEvents }) }}</span>
      </div>
    </div>

    <!-- Loading State -->
    <div v-if="isLoading" class="flex-1 flex flex-col items-center justify-center py-12 text-autobot-text-tertiary">
      <svg class="w-8 h-8 animate-spin mb-3" fill="none" viewBox="0 0 24 24">
        <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
        <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
      </svg>
      <span>{{ $t('fleet.nodeLifecyclePanel.loadingEvents') }}</span>
    </div>

    <!-- Load failure: the events are unknown, not empty (#19270) -->
    <div
      v-else-if="loadError"
      role="alert"
      class="flex-1 flex flex-col items-center justify-center gap-2 py-12 text-autobot-text-secondary"
      data-testid="lifecycle-load-error"
    >
      <p class="text-center">{{ $t('fleet.nodeLifecyclePanel.eventsUnavailable') }}</p>
      <BaseButton variant="secondary" size="sm" @click="restartEvents">{{ $t('fleet.nodeLifecyclePanel.retry') }}</BaseButton>
    </div>

    <!-- Empty State -->
    <div
      v-else-if="filteredEvents.length === 0"
      class="flex-1 flex flex-col items-center justify-center py-12 text-autobot-text-tertiary"
    >
      <svg class="w-12 h-12 mb-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" />
      </svg>
      <p v-if="events.length === 0" class="text-center">{{ $t('fleet.nodeLifecyclePanel.noLifecycleEventsRecordedYet') }}<br />
        <span class="text-sm">{{ $t('fleet.nodeLifecyclePanel.eventsWillAppearHereAsThey') }}</span>
      </p>
      <p v-else>{{ $t('fleet.nodeLifecyclePanel.noEventsMatchTheCurrentFilters') }}</p>
    </div>

    <!-- Events Table -->
    <div v-else class="flex-1 overflow-y-auto">
      <table class="w-full">
        <thead class="bg-autobot-bg-secondary sticky top-0">
          <tr>
            <th class="w-10 px-4 py-2 text-left text-xs font-semibold text-autobot-text-tertiary uppercase tracking-wider"></th>
            <th class="w-40 px-4 py-2 text-left text-xs font-semibold text-autobot-text-tertiary uppercase tracking-wider">{{ $t('fleet.nodeLifecyclePanel.time') }}</th>
            <th class="w-44 px-4 py-2 text-left text-xs font-semibold text-autobot-text-tertiary uppercase tracking-wider">{{ $t('fleet.nodeLifecyclePanel.type2') }}</th>
            <th class="px-4 py-2 text-left text-xs font-semibold text-autobot-text-tertiary uppercase tracking-wider">{{ $t('fleet.nodeLifecyclePanel.message') }}</th>
            <th class="w-24 px-4 py-2 text-left text-xs font-semibold text-autobot-text-tertiary uppercase tracking-wider">{{ $t('fleet.nodeLifecyclePanel.duration') }}</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-autobot-border-subtle">
          <tr
            v-for="event in filteredEvents"
            :key="event.id"
            :class="[
              'hover:bg-autobot-bg-hover transition-colors',
              event.severity === 'error' || event.severity === 'critical' ? 'bg-autobot-error-bg' : '',
              event.severity === 'warning' ? 'bg-autobot-warning-bg' : '',
            ]"
          >
            <!-- Severity Icon -->
            <td class="px-4 py-3">
              <div
                :class="[
                  'w-7 h-7 rounded-full flex items-center justify-center',
                  getSeverityClasses(event.severity).bg,
                ]"
              >
                <svg
                  :class="['w-4 h-4', getSeverityClasses(event.severity).icon]"
                  fill="none"
                  stroke="currentColor"
                  viewBox="0 0 24 24"
                >
                  <path
                    stroke-linecap="round"
                    stroke-linejoin="round"
                    stroke-width="2"
                    :d="getSeverityIcon(event.severity)"
                  />
                </svg>
              </div>
            </td>

            <!-- Time -->
            <td class="px-4 py-3">
              <div class="text-sm text-autobot-text-primary">{{ formatFullTime(event.timestamp) }}</div>
              <div class="text-xs text-autobot-text-tertiary">{{ formatCompactRelativeTime(event.timestamp) }}</div>
            </td>

            <!-- Event Type -->
            <td class="px-4 py-3">
              <div class="inline-flex items-center gap-2 px-2 py-1 bg-autobot-pill-idle-bg rounded-sm text-sm font-medium text-autobot-pill-idle-fg">
                <svg class="w-4 h-4 text-autobot-text-tertiary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="getEventIcon(event.event_type)" />
                </svg>
                {{ formatEventType(event.event_type) }}
              </div>
            </td>

            <!-- Message -->
            <td class="px-4 py-3">
              <div class="text-sm text-autobot-text-primary">{{ event.message }}</div>
              <div
                v-if="event.details && Object.keys(event.details).length > 0"
                class="flex flex-wrap gap-1 mt-1"
              >
                <span
                  v-for="(value, key) in event.details"
                  :key="key"
                  class="inline-flex px-1.5 py-0.5 text-xs bg-autobot-pill-idle-bg text-autobot-pill-idle-fg rounded-sm"
                >
                  {{ formatDetailKey(String(key)) }}: {{ value }}
                </span>
              </div>
            </td>

            <!-- Duration -->
            <td class="px-4 py-3">
              <span v-if="event.duration_ms" class="text-sm font-mono text-autobot-text-secondary">
                {{ formatDuration(event.duration_ms, DURATION_OPTIONS) }}
              </span>
              <span v-else class="text-autobot-text-tertiary">-</span>
            </td>
          </tr>
        </tbody>
      </table>

      <!-- Load More Button -->
      <div v-if="hasMore" class="flex justify-center py-3 border-t border-autobot-border-subtle">
        <button
          @click="loadMoreEvents"
          :disabled="isLoadingMore"
          class="inline-flex items-center gap-2 px-4 py-2 text-sm text-autobot-primary hover:text-autobot-primary-hover disabled:opacity-50"
        >
          <svg
            v-if="isLoadingMore"
            class="w-4 h-4 animate-spin"
            fill="none"
            viewBox="0 0 24 24"
          >
            <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
            <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"></path>
          </svg>
          {{ isLoadingMore ? $t('fleet.nodeLifecyclePanel.loading') : $t('fleet.nodeLifecyclePanel.loadMoreEvents') }}
        </button>
      </div>
    </div>

    <!-- Footer -->
    <div class="flex items-center justify-between px-4 py-2 bg-autobot-bg-secondary border-t border-autobot-border">
      <label class="flex items-center gap-2 text-sm text-autobot-text-secondary cursor-pointer">
        <input
          type="checkbox"
          v-model="autoRefresh"
          class="w-4 h-4 text-autobot-primary border-autobot-border-strong rounded-sm focus:ring-autobot-primary"
        />{{ $t('fleet.nodeLifecyclePanel.autoRefreshEveryValue0S', { value0: Math.round(autoRefreshInterval / 1000) }) }}</label>
      <span v-if="lastRefresh" class="text-xs text-autobot-text-tertiary">{{ $t('fleet.nodeLifecyclePanel.lastUpdatedValue0', { value0: formatCompactRelativeTime(lastRefresh) }) }}</span>
    </div>
  </div>
</template>
