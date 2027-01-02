<script setup lang="ts">
// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * ApplicationLogs - the log files AutoBot's services write on a node (#11302).
 *
 * Which services a node has is the server's answer, from the registry (#22159): a list kept here
 * offered services the node does not run and left out the ones it does.
 */

import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  BaseAlert, BaseBadge, BaseButton, BaseFormField, BaseInput, BasePagination, BaseTable, EmptyState, createLogger,
  type BaseTableColumn, type SemanticVariant, type TableRow,
} from '@autobot/ui'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { useSlmApi } from '@/composables/useSlmApi'
import { formatFleetDateTime } from '@/composables/useTimezone'
import { useFleetStore } from '@/stores/fleet'
import type { AppLogsResponse } from '@/types/api-responses'
import { errorText } from '@/utils/errorText'

const logger = createLogger('ApplicationLogs')
const NS = 'monitoring.logViewer.appLogs'
const PER_PAGE = 100
/** How far back the server reads: a week. */
const MAX_HOURS = 168
const CONTROL = 'px-3 py-2 text-sm border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary disabled:opacity-50'

/** The levels the server finds in a log line, with their word and colour. */
const SEVERITIES: { value: string; label: string; variant: SemanticVariant }[] = [
  { value: 'CRITICAL', label: 'severityCritical', variant: 'error' },
  { value: 'ERROR', label: 'severityError', variant: 'error' },
  { value: 'WARNING', label: 'severityWarning', variant: 'warning' },
  { value: 'INFO', label: 'severityInfo', variant: 'info' },
  { value: 'DEBUG', label: 'severityDebug', variant: 'neutral' },
]

const { t } = useI18n()
const { getAppLogs, getAppLogServices } = useSlmApi()
const fleetStore = useFleetStore()

const nodeId = ref('')
const services = ref<string[]>([])
const service = ref('')
const severity = ref('')
const hours = ref('1')
const query = ref('')
const page = ref(1)
const log = ref<AppLogsResponse | null>(null)

const { loading: servicesLoading, error: servicesError, load: loadServices, cancel: cancelServices } = useLatestLoad()
const { loading: logLoading, error: logError, load: loadLog, cancel: cancelLog } = useLatestLoad()

const loading = computed(() => servicesLoading.value || logLoading.value)
const total = computed(() => log.value?.total ?? 0)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / PER_PAGE)))
const rows = computed<TableRow[]>(() => (log.value?.entries ?? []).map((entry) => ({ ...entry })))
const columns = computed<BaseTableColumn[]>(() => [
  { key: 'timestamp', label: t(`${NS}.time`) },
  { key: 'severity', label: t(`${NS}.severity`) },
  { key: 'message', label: t(`${NS}.message`), monospace: true, wrap: true },
])
/** A line without a time of its own shows the time of the line before it, as the moment after which it was written. */
function timeOf(row: TableRow): string {
  const time = formatFleetDateTime(row.timestamp as string | null, '—')
  return row.timestamp_inherited ? t(`${NS}.timeAfter`, { time }) : time
}
const severityOf = (value: unknown) => SEVERITIES.find((known) => known.value === value)

/** The log may have become shorter than the page asked for: then its last page is read. */
function showLog(found: AppLogsResponse): void {
  log.value = found
  if (page.value <= totalPages.value) return
  page.value = totalPages.value
  if (found.total > 0) void readLog()
}

/** Reads the chosen page of the chosen service's log. */
function readLog(): Promise<void> {
  const asked = {
    node_id: nodeId.value,
    service: service.value,
    severity: severity.value || undefined,
    hours: Number(hours.value),
    q: query.value || undefined,
    page: page.value,
    per_page: PER_PAGE,
  }
  return loadLog(() => getAppLogs(asked), showLog, (err) => {
    logger.error('Failed to fetch application logs:', err)
    log.value = null
    return errorText(err)
  })
}

/** Takes the node's services. The one in use stays when the node has it; then its log is read. */
function showServices(found: string[]): void {
  services.value = found
  if (!found.includes(service.value)) {
    service.value = found[0] ?? ''
    page.value = 1
    log.value = null
  }
  if (service.value) void readLog()
  else cancelLog()
}

/** The services may have changed since the last look, so a refresh asks for them too. */
function refresh(): Promise<void> {
  return loadServices(() => getAppLogServices(nodeId.value), (found) => showServices(found.services), (err) => {
    logger.error('Failed to fetch the services of a node:', err)
    return errorText(err)
  })
}

/** Nothing of the last node may stay on the screen, and an answer still on its way is dropped. */
function chooseNode(): void {
  cancelServices()
  cancelLog()
  services.value = []
  log.value = null
  page.value = 1
  if (nodeId.value) void refresh()
}

function applyFilters(): void {
  hours.value = String(Math.min(MAX_HOURS, Math.max(1, Math.trunc(Number(hours.value)) || 1)))
  page.value = 1
  if (service.value && services.value.length > 0) void readLog()
}

function goToPage(next: number): void {
  page.value = next
  void readLog()
}

onMounted(() => { void fleetStore.fetchNodes() })
</script>

<template>
  <div class="space-y-4">
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border px-4 pt-4 flex flex-wrap items-end gap-x-4">
      <BaseFormField v-slot="{ id }" :label="t(`${NS}.node`)">
        <select :id="id" v-model="nodeId" :class="CONTROL" data-testid="app-log-node" @change="chooseNode">
          <option value="">{{ t(`${NS}.selectNode`) }}</option>
          <option v-for="node in fleetStore.nodeList" :key="node.node_id" :value="node.node_id">{{ node.hostname }}</option>
        </select>
      </BaseFormField>
      <BaseFormField v-slot="{ id }" :label="t(`${NS}.service`)">
        <select :id="id" v-model="service" :class="CONTROL" :disabled="services.length === 0" data-testid="app-log-service" @change="applyFilters">
          <option v-for="name in services" :key="name" :value="name">{{ name }}</option>
        </select>
      </BaseFormField>
      <BaseFormField v-slot="{ id }" :label="t(`${NS}.severity`)">
        <select :id="id" v-model="severity" :class="CONTROL" @change="applyFilters">
          <option value="">{{ t(`${NS}.allSeverities`) }}</option>
          <option v-for="level in SEVERITIES" :key="level.value" :value="level.value">{{ t(`${NS}.${level.label}`) }}</option>
        </select>
      </BaseFormField>
      <BaseInput v-model="hours" class="mb-4 w-32" type="number" min="1" :max="MAX_HOURS" :label="t(`${NS}.hours`)" @change="applyFilters" />
      <BaseInput v-model="query" class="mb-4 flex-1 min-w-[200px]" type="search" :label="t(`${NS}.searchLabel`)" :placeholder="t(`${NS}.search`)" @change="applyFilters" />
      <BaseButton class="mb-4" variant="secondary" :disabled="!nodeId" @click="refresh">{{ t(`${NS}.refresh`) }}</BaseButton>
    </div>

    <BaseAlert v-if="servicesError" variant="error" :message="t(`${NS}.servicesError`, { error: servicesError })" data-testid="app-log-services-error" />
    <BaseAlert v-if="logError" variant="error" :message="t(`${NS}.fetchError`, { error: logError })" data-testid="app-log-error" />

    <EmptyState v-if="!nodeId" :title="t(`${NS}.selectNode`)" />
    <EmptyState
      v-else-if="!loading && !servicesError && services.length === 0"
      :title="t(`${NS}.noServicesTitle`)" :description="t(`${NS}.noServicesBody`)" data-testid="app-log-no-services"
    />
    <BaseAlert
      v-else-if="log && !log.log_available && !loading" variant="warning" data-testid="app-log-unavailable"
      :title="t(`${NS}.unavailableTitle`, { service: log.service })" :message="t(`${NS}.unavailableBody`)"
    />
    <!-- Rows of another service, filter or page never stand in for the ones being read; the pager keeps its focus. -->
    <BaseTable
      v-else-if="log || loading"
      :columns="columns" :rows="rows" row-key="line_number" size="compact" data-testid="app-log-entries"
      :aria-label="t(`${NS}.applicationLogs`)"
      :loading="loading" :loading-label="t(`${NS}.loadingLogs`)" :empty-title="t(`${NS}.noLogsFound`)"
    >
      <template #cell-timestamp="{ row }">{{ timeOf(row) }}</template>
      <template #cell-severity="{ value }">
        <BaseBadge v-if="severityOf(value)" size="sm" :rounded="false" :variant="severityOf(value)?.variant">{{ t(`${NS}.${severityOf(value)?.label}`) }}</BaseBadge>
      </template>
      <template #footer>
        <BasePagination
          :page="page" :total-pages="totalPages" :label="t(`${NS}.pagesLabel`)"
          :labels="{ previous: t(`${NS}.previous`), next: t(`${NS}.next`) }" @update:page="goToPage"
        >
          <template v-if="!loading" #summary>
            {{ t(`${NS}.showingCountOfTotalEntries`, { count: rows.length, total }) }} · {{ t(`${NS}.pageOfTotal`, { page, totalPages }) }}
          </template>
        </BasePagination>
      </template>
    </BaseTable>
  </div>
</template>
