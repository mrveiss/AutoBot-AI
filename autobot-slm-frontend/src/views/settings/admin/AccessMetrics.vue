<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!-- AccessMetrics: access control violations by endpoint, user and day (#580, #17813). -->
<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseCard, BaseProgress, BaseSpinner, BaseTable, EmptyState, createDateFormatter } from '@autobot/ui'
import type { ViolationStatistics } from '@/composables/useFeatureFlagsApi'

const NS = 'settings.featureFlags.accessMetrics'
const { t, locale } = useI18n()

const props = defineProps<{
  metrics: ViolationStatistics | null
  loading: boolean
  days: number
  error?: string | null
  compact?: boolean
}>()

const emit = defineEmits<{
  (e: 'refresh', days: number): void
  (e: 'retry'): void
  (e: 'view-endpoint', endpoint: string): void
  (e: 'view-user', username: string): void
}>()

const top = (counts: Record<string, number> | undefined): [string, number][] =>
  Object.entries(counts ?? {}).sort(([, a], [, b]) => b - a).slice(0, 10)
const maxOf = (counts: Record<string, number> | undefined): number => Math.max(...Object.values(counts ?? {}), 1)
const percent = (value: number, max: number): number => Math.min((value / max) * 100, 100)

const breakdowns = computed(() => [
  { id: 'endpoint', title: t(`${NS}.byEndpoint`), empty: t(`${NS}.noEndpointData`), counts: props.metrics?.by_endpoint },
  { id: 'user', title: t(`${NS}.byUser`), empty: t(`${NS}.noUserData`), counts: props.metrics?.by_user },
])
const daily = computed(() => Object.entries(props.metrics?.by_day ?? {}).sort(([a], [b]) => a.localeCompare(b)))

const summary = computed(() => [
  { label: t(`${NS}.totalViolations`), value: props.metrics?.total_violations ?? 0 },
  { label: t(`${NS}.endpointsAffected`), value: Object.keys(props.metrics?.by_endpoint ?? {}).length },
  { label: t(`${NS}.usersInvolved`), value: Object.keys(props.metrics?.by_user ?? {}).length },
  { label: t(`${NS}.daysAnalyzed`), value: props.metrics?.period_days ?? 0 },
])

const trend = computed(() => {
  const change = props.metrics?.daily_change_percent
  if (change === undefined) return ''
  const sign = change > 0 ? '+' : ''
  return `${sign}${change}% ${t(`${NS}.vsYesterday`)}`
})

const formatDay = createDateFormatter({ kind: 'date', locale: () => locale.value, intl: { weekday: 'short' } })
const formatTime = createDateFormatter({
  locale: () => locale.value,
  unit: 'seconds',
  intl: { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' },
})

const columns = computed(() => [
  { key: 'time', label: t(`${NS}.time`) },
  { key: 'username', label: t(`${NS}.user`) },
  { key: 'endpoint', label: t(`${NS}.endpoint`), wrap: true },
  { key: 'actual_owner', label: t(`${NS}.owner`) },
])
const recent = computed(() =>
  (props.metrics?.recent_violations ?? []).slice(0, 10).map((entry) => ({ ...entry, time: formatTime(entry.timestamp) })),
)

function view(kind: string, name: string): void {
  if (kind === 'endpoint') emit('view-endpoint', name)
  else emit('view-user', name)
}
</script>

<template>
  <BaseCard
    :title="$t('settings.featureFlags.accessMetrics.title')"
    :subtitle="compact ? undefined : $t('settings.featureFlags.accessMetrics.description')"
  >
    <template #actions>
      <div class="flex items-center gap-2">
        <select
          :value="days"
          class="text-sm rounded-md border border-autobot-border bg-autobot-bg-secondary text-autobot-text-primary p-1"
          :aria-label="$t('settings.featureFlags.accessMetrics.title')"
          data-testid="metrics-period"
          @change="emit('refresh', Number(($event.target as HTMLSelectElement).value))"
        >
          <option :value="7">{{ $t('settings.featureFlags.accessMetrics.last7Days') }}</option>
          <option :value="14">{{ $t('settings.featureFlags.accessMetrics.last14Days') }}</option>
          <option :value="30">{{ $t('settings.featureFlags.accessMetrics.last30Days') }}</option>
        </select>
        <BaseButton size="sm" variant="secondary" :disabled="loading" data-testid="metrics-refresh" @click="emit('refresh', days)">
          {{ $t('common.refresh') }}
        </BaseButton>
      </div>
    </template>

    <BaseAlert v-if="error" variant="error" :message="error" data-testid="flags-metrics-failed">
      <template #actions>
        <BaseButton size="sm" variant="secondary" data-testid="metrics-retry" @click="emit('retry')">
          {{ $t('settings.featureFlags.retry') }}
        </BaseButton>
      </template>
    </BaseAlert>
    <div v-else-if="!metrics" class="flex justify-center p-4"><BaseSpinner v-if="loading" /></div>
    <EmptyState v-else-if="metrics.total_violations === 0" :title="$t('settings.featureFlags.accessMetrics.noData')" />
    <div v-else class="space-y-4">
      <dl class="grid grid-cols-2 md:grid-cols-4 gap-3">
        <div v-for="item in summary" :key="item.label" class="p-3 rounded-lg border border-autobot-border">
          <dd class="text-2xl font-bold text-autobot-text-primary">{{ item.value }}</dd>
          <dt class="text-xs text-autobot-text-tertiary">{{ item.label }}</dt>
        </div>
      </dl>
      <p v-if="trend" class="text-sm text-autobot-text-secondary">{{ trend }}</p>

      <div v-if="!compact" class="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div v-for="group in breakdowns" :key="group.id" :data-testid="`metrics-by-${group.id}`">
          <h4 class="font-semibold text-sm text-autobot-text-primary mb-2">{{ group.title }}</h4>
          <p v-if="!top(group.counts).length" class="text-sm text-autobot-text-tertiary">{{ group.empty }}</p>
          <button
            v-for="[name, count] in top(group.counts)"
            :key="name"
            type="button"
            class="w-full text-left p-2 rounded-md hover:bg-autobot-bg-hover"
            @click="view(group.id, name)"
          >
            <span class="flex justify-between gap-2 text-sm text-autobot-text-secondary mb-1">
              <span class="font-mono break-all">{{ name }}</span><span>{{ count }}</span>
            </span>
            <BaseProgress size="sm" :value="percent(count, maxOf(group.counts))" :label="name" />
          </button>
        </div>
      </div>

      <div v-if="!compact">
        <h4 class="font-semibold text-sm text-autobot-text-primary mb-2">{{ $t('settings.featureFlags.accessMetrics.dailyTrend') }}</h4>
        <p v-if="!daily.length" class="text-sm text-autobot-text-tertiary">{{ $t('settings.featureFlags.accessMetrics.noTrendData') }}</p>
        <div v-for="[date, count] in daily" :key="date" class="flex items-center gap-3 text-sm text-autobot-text-secondary">
          <span class="w-12">{{ formatDay(date) }}</span>
          <BaseProgress class="flex-1" :value="percent(count, maxOf(metrics.by_day))" :label="date" />
          <span class="w-10 text-right">{{ count }}</span>
        </div>
      </div>

      <div v-if="!compact && recent.length">
        <h4 class="font-semibold text-sm text-autobot-text-primary mb-2">{{ $t('settings.featureFlags.accessMetrics.recentViolations') }}</h4>
        <BaseTable :columns="columns" :rows="recent" :aria-label="$t('settings.featureFlags.accessMetrics.recentViolations')" />
      </div>
    </div>
  </BaseCard>
</template>
