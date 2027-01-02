<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  The one header of every Codebase Analytics section (#24631). The buttons are at the right, always in this
  order: the section's own (`actions`), Refresh, Markdown, JSON.
-->
<template>
  <div class="analytics-section-header">
    <div class="analytics-section-header__title">
      <component :is="`h${level}`">
        <Icon :name="icon" /> {{ title }}
        <span v-if="count" class="total-count">{{ count }}</span>
      </component>
      <slot name="badge" />
      <span v-if="state" class="analytics-section-header__state" role="status">{{ state }}</span>
      <span v-if="resultText" class="analytics-section-header__state" role="status" data-testid="result-time">{{ resultText }}</span>
    </div>
    <div class="analytics-section-header__actions">
      <slot name="actions" />
      <SectionButton
        v-if="refreshable"
        class="section-refresh-btn"
        icon="sync-alt"
        :label="$t('analytics.codebase.actions.refresh')"
        :loading="loading"
        :reason="refreshReason"
        @click="emit('refresh')"
      />
      <SectionExportButtons v-if="exportable" :reason="exportReason" @export="(fmt) => emit('export', fmt)" />
    </div>
  </div>
  <SectionStatus v-if="runNote" :error="runNote" has-content verbatim :retryable="false" :note="isRunning" />
</template>

<script setup lang="ts">
import { computed, inject } from 'vue'
import { useI18n } from 'vue-i18n'
import { createDateFormatter } from '@/utils/formatHelpers'
import SectionStatus from '@/components/analytics/SectionStatus.vue'
import { RESULT_TIMES_KEY, type LatestRun, type ResultKey, type ResultTime } from '@/composables/analytics/resultTimes'
import { injectStaleResults, type StaleResultKind } from '@/composables/analytics/useStaleResults'
import Icon, { type IconName } from '@/components/ui/Icon.vue'
import SectionButton from '@/components/analytics/SectionButton.vue'
import SectionExportButtons from '@/components/analytics/SectionExportButtons.vue'

const props = withDefaults(
  defineProps<{
    icon: IconName
    title: string
    level?: 3 | 4
    /** The number beside the title, already worded. */
    count?: string
    /** A short state beside the heading. */
    state?: string
    refreshable?: boolean
    loading?: boolean
    refreshReason?: string
    exportable?: boolean
    exportReason?: string
    /** The stored result(s) this section shows; their time is said beside the title (#20491). */
    resultOf?: ResultKey | ResultKey[]
    /** The same, for a section that knows the time itself. */
    completedAt?: string
    stale?: boolean
    latestRun?: LatestRun
  }>(),
  { level: 3, count: '', state: '', refreshable: true, loading: false, refreshReason: '', exportable: true, exportReason: '', resultOf: undefined, completedAt: undefined, stale: false, latestRun: undefined },
)

const emit = defineEmits<{ refresh: []; export: [format: 'md' | 'json'] }>()

const { t } = useI18n()
const timeOf = inject(RESULT_TIMES_KEY, null)
const staleResults = injectStaleResults()
const formatTime = createDateFormatter({ intl: { dateStyle: 'medium', timeStyle: 'short' } })

const times = computed(() =>
  [props.resultOf ?? []]
    .flat()
    .map((key) => timeOf?.(key) ?? staleResults?.times[key as StaleResultKind])
    .filter((time): time is ResultTime => !!time),
)

// A section with several results names the oldest, and only when each list with rows has a time.
const resultText = computed(() => {
  const oldest = times.value.some((time) => time.untimed) ? undefined : times.value.map((time) => time.completedAt).filter(Boolean).sort()[0]
  const completedAt = props.completedAt ?? oldest
  const parts: string[] = []
  if (completedAt) parts.push(t('analytics.codebase.lastResult.resultOf', { time: formatTime(completedAt) }))
  if (props.stale || times.value.some((time) => time.stale)) parts.push(t('analytics.codebase.lastResult.stale'))
  const tooLarge = times.value.filter((time) => time.tooLarge)
  if (tooLarge.length) {
    const key = tooLarge.some((time) => time.overShown) ? 'tooLargeEarlier' : 'tooLarge'
    parts.push(t(`analytics.codebase.lastResult.${key}`))
  }
  if (times.value.some((time) => time.error)) parts.push(t('analytics.codebase.lastResult.unreadable'))
  return parts.join(' · ')
})

const latest = computed(() => props.latestRun ?? times.value.find((time) => time.latestRun)?.latestRun)
const isRunning = computed(() => latest.value === 'running')
const runNote = computed(() => {
  const run = latest.value
  if (!run) return ''
  return t(run === 'running' ? 'analytics.codebase.lastResult.newerRunning' : 'analytics.codebase.lastResult.latestFailed')
})
</script>

<style scoped src="@/components/analytics/styles/section-header.css"></style>
