<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * TracingView - Distributed trace browser
 *
 * Provides filtering, sorting, pagination, and expandable span waterfall
 * for trace inspection.
 * Issue #752 - Comprehensive performance monitoring.
 */

import { ref, computed, onMounted, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, usePagination, BasePagination, formatDuration } from '@autobot/ui'
import { usePerformanceMonitoring } from '@/composables/usePerformanceMonitoring'
import { formatFleetDateTime } from '@/composables/useTimezone'
import type {
  TraceItem,
  TraceDetail,
  TraceSpan,
  TraceQueryParams,
} from '@/composables/usePerformanceMonitoring'

const {
  traces,
  traceTotal,
  loading,
  error,
  fetchTraces,
  fetchTraceDetail,
} = usePerformanceMonitoring()

// Filter state
const timeRange = ref('24')
const statusFilter = ref('all')
const nodeFilter = ref('')

// Server-side pagination via shared @autobot/ui composable (#10885).
// The API returns one page of traces; the composable owns page state +
// navigation and re-fetches through onPageChange. serverTotalItems tracks the
// reactive trace total so totalPages/next/prev stay in sync after each fetch.
const {
  currentPage: page,
  itemsPerPage: pageSize,
  totalPages,
  goToPage,
} = usePagination<TraceItem>(traces, {
  itemsPerPage: 50,
  serverTotalItems: traceTotal,
  onPageChange: () => loadTraces(),
})

// Expanded trace detail
const expandedTraceId = ref<string | null>(null)
const expandedDetail = ref<TraceDetail | null>(null)
const detailLoading = ref(false)

const { t } = useI18n()

const timeRangeOptions = computed(() => [
  { label: t('performance.tracingView.range.1h'), value: '1' },
  { label: t('performance.tracingView.range.6h'), value: '6' },
  { label: t('performance.tracingView.range.24h'), value: '24' },
  { label: t('performance.tracingView.range.7d'), value: '168' },
])

const statusOptions = [
  { label: 'All', value: 'all' },
  { label: 'OK', value: 'ok' },
  { label: 'Error', value: 'error' },
  { label: 'Timeout', value: 'timeout' },
]

/**
 * Build query params from current filter state.
 */
function buildParams(): TraceQueryParams {
  return {
    hours: parseInt(timeRange.value, 10),
    status: statusFilter.value === 'all' ? undefined : statusFilter.value,
    node_id: nodeFilter.value || undefined,
    page: page.value,
    per_page: pageSize.value,
  }
}

/**
 * Load traces with current filters.
 */
async function loadTraces(): Promise<void> {
  await fetchTraces(buildParams())
}

/**
 * Handle filter change.
 */
function onFilterChange(): void {
  page.value = 1
  loadTraces()
}

/**
 * Toggle trace detail expansion.
 */
async function toggleExpand(trace: TraceItem): Promise<void> {
  if (expandedTraceId.value === trace.trace_id) {
    expandedTraceId.value = null
    expandedDetail.value = null
    return
  }
  expandedTraceId.value = trace.trace_id
  detailLoading.value = true
  expandedDetail.value = await fetchTraceDetail(trace.trace_id)
  detailLoading.value = false
}

/**
 * Build a tree structure from flat spans.
 *
 * Helper for toggleExpand display (Issue #752).
 */
function buildSpanTree(
  spans: TraceSpan[]
): Array<TraceSpan & { children: TraceSpan[]; depth: number }> {
  type SpanNode = TraceSpan & { children: SpanNode[]; depth: number }

  const map = new Map<string, SpanNode>()
  const roots: SpanNode[] = []

  for (const span of spans) {
    map.set(span.span_id, { ...span, children: [], depth: 0 })
  }

  for (const node of map.values()) {
    if (node.parent_span_id && map.has(node.parent_span_id)) {
      const parent = map.get(node.parent_span_id)!
      node.depth = parent.depth + 1
      parent.children.push(node)
    } else {
      roots.push(node)
    }
  }

  return flattenTree(roots)
}

/**
 * Flatten nested span tree into ordered list for rendering.
 *
 * Helper for buildSpanTree (Issue #752).
 */
function flattenTree(
  nodes: Array<TraceSpan & { children: Array<TraceSpan & { children: unknown[]; depth: number }>; depth: number }>
): Array<TraceSpan & { children: TraceSpan[]; depth: number }> {
  const result: Array<TraceSpan & { children: TraceSpan[]; depth: number }> = []
  for (const node of nodes) {
    result.push(node as TraceSpan & { children: TraceSpan[]; depth: number })
    if (node.children.length > 0) {
      result.push(
        ...flattenTree(
          node.children as Array<TraceSpan & { children: Array<TraceSpan & { children: unknown[]; depth: number }>; depth: number }>
        )
      )
    }
  }
  return result
}

/**
 * Compute the width percentage of a span relative to total trace duration.
 */
function spanWidthPercent(span: TraceSpan, totalMs: number): number {
  if (totalMs <= 0) return 0
  return Math.max(1, (span.duration_ms / totalMs) * 100)
}

/**
 * Get status badge classes for a status string.
 */
function statusBadgeClass(status: string): string {
  switch (status) {
    case 'ok': return 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg'
    case 'error': return 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg'
    case 'timeout': return 'bg-autobot-pill-warn-bg text-autobot-pill-warn-fg'
    default: return 'bg-autobot-bg-tertiary text-autobot-text-secondary'
  }
}

/**
 * Get span bar color class for a status string.
 */
function spanBarColor(status: string): string {
  switch (status) {
    case 'ok': return 'bg-autobot-dot-ok'
    case 'error': return 'bg-autobot-dot-bad'
    case 'timeout': return 'bg-autobot-dot-warn'
    default: return 'bg-autobot-dot-idle'
  }
}

/**
 * Format duration for display.
 */

// Watch for filter changes that require immediate reload
watch([timeRange, statusFilter], () => {
  onFilterChange()
})

onMounted(() => {
  loadTraces()
})
</script>

<template>
  <div class="p-6">
    <!-- Error Banner -->
    <BaseAlert v-if="error" variant="error" class="mb-4" :message="error" />

    <!-- Filter Bar -->
    <div class="flex flex-wrap items-center gap-3 mb-4">
      <!-- Time Range -->
      <div class="flex items-center gap-1">
        <span class="text-sm text-autobot-text-tertiary">{{ $t('performance.tracingView.time') }}</span>
        <div class="flex rounded-lg border border-autobot-border-strong overflow-hidden">
          <button
            v-for="opt in timeRangeOptions"
            :key="opt.value"
            @click="timeRange = opt.value"
            :class="[
              'px-3 py-1.5 text-xs font-medium transition-colors',
              timeRange === opt.value
                ? 'bg-autobot-primary text-autobot-text-on-primary'
                : 'bg-autobot-bg-secondary text-autobot-text-secondary hover:bg-autobot-bg-hover'
            ]"
          >
            {{ opt.label }}
          </button>
        </div>
      </div>

      <!-- Status Filter -->
      <div class="flex items-center gap-1">
        <span class="text-sm text-autobot-text-tertiary">{{ $t('performance.tracingView.status') }}</span>
        <select
          v-model="statusFilter"
          class="text-sm border border-autobot-border-strong rounded-lg px-2 py-1.5 bg-autobot-bg-input"
        >
          <option v-for="opt in statusOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
      </div>

      <!-- Node Filter -->
      <div class="flex items-center gap-1">
        <span class="text-sm text-autobot-text-tertiary">{{ $t('performance.tracingView.node') }}</span>
        <input
          v-model="nodeFilter"
          type="text"
          :placeholder="$t('performance.tracingView.nodeID')"
          class="text-sm border border-autobot-border-strong rounded-lg px-2 py-1.5 w-36"
          @keyup.enter="onFilterChange"
        />
      </div>

      <button
        @click="onFilterChange"
        class="px-3 py-1.5 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover"
      >
        {{ $t('performance.tracingView.apply') }}
      </button>

      <div class="flex-1"></div>

      <span class="text-sm text-autobot-text-tertiary">{{ $t('performance.tracingView.value0TracePlural', { value0: traceTotal.toLocaleString(), plural: traceTotal !== 1 ? 's' : '' }) }}</span>
    </div>

    <!-- Traces Table -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border mb-4">
      <div v-if="traces.length === 0 && !loading" class="p-8 text-center text-autobot-text-tertiary">
        {{ $t('performance.tracingView.noTracesFoundFor') }}
      </div>
      <div v-else class="overflow-x-auto">
        <table class="min-w-full divide-y divide-autobot-border">
          <thead class="bg-autobot-bg-secondary">
            <tr>
              <th class="w-8 px-2 py-2"></th>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">
                {{ $t('performance.tracingView.name') }}
              </th>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">
                {{ $t('performance.tracingView.duration') }}
              </th>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">
                {{ $t('performance.tracingView.spans') }}
              </th>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">
                {{ $t('performance.tracingView.status1') }}
              </th>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">
                {{ $t('performance.tracingView.node1') }}
              </th>
              <th class="px-4 py-2 text-left text-xs font-medium text-autobot-text-tertiary uppercase">
                {{ $t('performance.tracingView.time1') }}
              </th>
            </tr>
          </thead>
          <tbody class="divide-y divide-autobot-border">
            <template v-for="trace in traces" :key="trace.trace_id">
              <!-- Trace Row -->
              <tr
                class="hover:bg-autobot-bg-hover cursor-pointer"
                @click="toggleExpand(trace)"
              >
                <td class="px-2 py-2 text-center text-autobot-text-tertiary">
                  <svg
                    :class="[
                      'w-4 h-4 transition-transform',
                      expandedTraceId === trace.trace_id ? 'rotate-90' : ''
                    ]"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                  >
                    <path
                      stroke-linecap="round"
                      stroke-linejoin="round"
                      stroke-width="2"
                      d="M9 5l7 7-7 7"
                    />
                  </svg>
                </td>
                <td class="px-4 py-2 text-sm text-autobot-text-primary font-medium max-w-xs truncate">
                  {{ trace.name }}
                </td>
                <td class="px-4 py-2 text-sm font-mono">
                  {{ formatDuration(trace.duration_ms, { style: 'msSeconds2dp' }) }}
                </td>
                <td class="px-4 py-2 text-sm text-autobot-text-secondary">{{ trace.span_count }}</td>
                <td class="px-4 py-2">
                  <span
                    :class="[
                      'px-2 py-0.5 text-xs font-medium rounded-full',
                      statusBadgeClass(trace.status)
                    ]"
                  >
                    {{ trace.status }}
                  </span>
                </td>
                <td class="px-4 py-2 text-sm text-autobot-text-tertiary">
                  {{ trace.source_node_id ?? '-' }}
                </td>
                <td class="px-4 py-2 text-sm text-autobot-text-tertiary whitespace-nowrap">
                  {{ formatFleetDateTime(trace.created_at) }}
                </td>
              </tr>

              <!-- Expanded Span Waterfall -->
              <tr v-if="expandedTraceId === trace.trace_id">
                <td colspan="7" class="px-4 py-4 bg-autobot-bg-secondary">
                  <div v-if="detailLoading" class="text-center text-autobot-text-tertiary py-4">
                    {{ $t('performance.tracingView.loadingSpanDetails') }}
                  </div>
                  <div v-else-if="expandedDetail" class="space-y-1">
                    <div class="text-xs font-medium text-autobot-text-tertiary mb-2">{{ $t('performance.tracingView.spanWaterfallCountSpanPlural', { count: expandedDetail.spans.length, plural: expandedDetail.spans.length !== 1 ? 's' : '' }) }}</div>
                    <div
                      v-for="span in buildSpanTree(expandedDetail.spans)"
                      :key="span.span_id"
                      class="flex items-center gap-2"
                      :style="{ paddingLeft: `${span.depth * 20}px` }"
                    >
                      <span class="text-xs text-autobot-text-tertiary w-32 truncate shrink-0">
                        {{ span.service_name }}
                      </span>
                      <span class="text-xs text-autobot-text-secondary w-40 truncate shrink-0">
                        {{ span.name }}
                      </span>
                      <div class="flex-1 h-5 bg-autobot-bg-active rounded-sm relative">
                        <div
                          :class="['h-full rounded-sm', spanBarColor(span.status)]"
                          :style="{ width: `${spanWidthPercent(span, expandedDetail!.duration_ms)}%` }"
                        ></div>
                      </div>
                      <span class="text-xs font-mono text-autobot-text-secondary w-16 text-right shrink-0">
                        {{ formatDuration(span.duration_ms, { style: 'msSeconds2dp' }) }}
                      </span>
                      <span
                        :class="[
                          'px-1.5 py-0.5 text-xs font-medium rounded-sm',
                          statusBadgeClass(span.status)
                        ]"
                      >
                        {{ span.status }}
                      </span>
                    </div>
                  </div>
                  <div v-else class="text-center text-autobot-text-tertiary py-4">
                    {{ $t('performance.tracingView.failedToLoadSpan') }}
                  </div>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
    </div>

    <!-- Pagination -->
    <BasePagination
      v-if="totalPages > 1"
      :page="page"
      :total-pages="totalPages"
      show-first-last
      :labels="{ previous: $t('performance.tracingView.prev'), next: $t('performance.tracingView.next'), first: $t('performance.tracingView.first'), last: $t('performance.tracingView.last') }"
      :label="$t('performance.tracingView.paginationAria')"
      @update:page="goToPage"
    >
      <template #summary>{{ $t('performance.tracingView.pageValue0OfValue1', { value0: page, value1: totalPages }) }}</template>
    </BasePagination>
  </div>
</template>
