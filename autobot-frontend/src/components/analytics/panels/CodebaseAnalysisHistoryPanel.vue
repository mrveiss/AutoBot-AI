<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  Stored code-analysis history (#18748): list, delete, per-day trends and a two-file comparison, all served
  by the /code-intelligence analysis store through useCodeIntelligence.
-->
<template>
  <div class="analysis-history-section">
    <AnalyticsSectionHeader
      icon="history"
      :level="4"
      :title="$t('analytics.codebase.intelligence.analysisHistoryTitle')"
      :refresh-reason="deletingId !== null ? $t('analytics.codebase.sectionHeader.stillLoading') : ''"
      :exportable="false"
      @refresh="refresh"
    />
    <EmptyState
      v-if="!analysisHistory.length"
      compact
      :description="$t('analytics.codebase.intelligence.analysisHistoryEmpty')"
    />
    <div v-else class="history-list">
      <div v-for="entry in analysisHistory" :key="entry.id" class="history-item" data-testid="analysis-history-row">
        <div class="history-meta">
          <span class="history-language">{{ entry.language }}</span>
          <span v-if="entry.filename" class="history-filename">{{ entry.filename }}</span>
        </div>
        <div class="history-score" :class="getScoreClass(entry.quality_score)">
          {{ entry.quality_score }}
        </div>
        <div class="history-time">{{ formatTimestamp(entry.timestamp) }}</div>
        <BaseButton
          variant="ghost"
          size="sm"
          :aria-label="$t('analytics.codebase.intelligence.analysisHistoryDelete')"
          :disabled="deletingId !== null"
          @click="removeEntry(entry.id)"
        >
          <Icon name="trash" />
        </BaseButton>
      </div>
    </div>

    <div v-if="trends.length" class="history-list">
      <h5>{{ $t('analytics.codebase.intelligence.analysisTrendsTitle') }}</h5>
      <div class="history-item" data-testid="analysis-trend-header">
        <span class="history-meta">{{ $t('analytics.codebase.intelligence.analysisTrendsDate') }}</span>
        <span class="history-score">{{ $t('analytics.codebase.intelligence.analysisTrendsQuality') }}</span>
        <span class="history-time">{{ $t('analytics.codebase.intelligence.analysisTrendsIssues') }}</span>
      </div>
      <div v-for="point in trends" :key="point.date" class="history-item" data-testid="analysis-trend-row">
        <span class="history-meta">{{ point.date }}</span>
        <span class="history-score" :class="getScoreClass(point.quality_score)">{{ point.quality_score }}</span>
        <span class="history-time">{{ point.issues_count }}</span>
      </div>
    </div>

    <div v-if="filenames.length > 1" class="history-list">
      <h5>{{ $t('analytics.codebase.intelligence.analysisCompareTitle') }}</h5>
      <div class="history-item" data-testid="analysis-compare-row">
        <select v-model="file1" :aria-label="$t('analytics.codebase.intelligence.analysisCompareFirst')">
          <option v-for="name in filenames" :key="name" :value="name">{{ name }}</option>
        </select>
        <select v-model="file2" :aria-label="$t('analytics.codebase.intelligence.analysisCompareSecond')">
          <option v-for="name in filenames" :key="name" :value="name">{{ name }}</option>
        </select>
        <BaseButton variant="secondary" size="sm" :disabled="!canCompare" @click="runCompare">
          <Icon name="exchange-alt" />
          {{ $t('analytics.codebase.intelligence.analysisCompareAction') }}
        </BaseButton>
      </div>
      <p v-if="comparison" class="history-filename">
        {{ $t('analytics.codebase.intelligence.analysisCompareResult', {
          similarity: comparison.similarity_percent,
          change: comparison.quality_change,
        }) }}
      </p>
    </div>
    <BaseAlert v-if="error" variant="error" :message="error" />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Icon from '@/components/ui/Icon.vue'
import AnalyticsSectionHeader from '@/components/analytics/AnalyticsSectionHeader.vue'
import { BaseAlert, BaseButton, EmptyState } from '@autobot/ui'
import { useCodeIntelligence } from '@/composables/useCodeIntelligence'
import type { ComparisonResult } from '@/composables/useCodeIntelligence'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { useLatestRequest } from '@/composables/useLatestRequest'
import { createDateFormatter } from '@/utils/formatHelpers'
import type { StoredAnalyses } from '@/composables/analytics/resultExports'

const { t } = useI18n()
const { confirm } = useConfirmDialog()
const {
  analysisHistory, trends, error,
  getAnalysisHistory, deleteAnalysis, getTrends, compareCode, clearErrors,
} = useCodeIntelligence()

// The section's export holds the stored analyses too (#24509).
const emit = defineEmits<{ loaded: [stored: StoredAnalyses] }>()
watch([analysisHistory, trends], () => emit('loaded', { analyses: analysisHistory.value, trends: trends.value }))

const file1 = ref('')
const file2 = ref('')
const comparison = ref<ComparisonResult | null>(null)
const deletingId = ref<string | null>(null)
const latestCompare = useLatestRequest()

const formatTimestamp = createDateFormatter({
  kind: 'date',
  intl: { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' },
})

// The store keys an analysis with no filename as "inline" (schemas_code_analysis.AnalysisCompareRequest).
const filenames = computed(() => [...new Set(analysisHistory.value.map(a => a.filename || 'inline'))])
const canCompare = computed(() => !!file1.value && !!file2.value && file1.value !== file2.value)

function getScoreClass(score: number): string {
  if (score >= 80) return 'score-high'
  if (score >= 60) return 'score-medium'
  return 'score-low'
}

async function refresh(): Promise<void> {
  clearErrors()
  await Promise.all([getAnalysisHistory(), getTrends()])
}

async function removeEntry(id: string): Promise<void> {
  const message = t('analytics.codebase.intelligence.analysisHistoryConfirmDelete')
  if (!(await confirm({ title: t('common.confirm'), message }))) return
  if (deletingId.value !== null) return
  deletingId.value = id
  try {
    // Success or failure, reload what the store holds now: a failed delete may have completed partway (or on a
    // retry), and a successful one revoked every list request sent before it.
    await deleteAnalysis(id)
    await Promise.all([getAnalysisHistory(), getTrends()])
  } finally {
    deletingId.value = null
  }
}

// A stale pick or result would name files that are no longer in the history (for example after a delete).
watch(() => JSON.stringify(filenames.value), () => {
  file1.value = ''
  file2.value = ''
})

// The backend compares the NEWEST analysis of each file, so a result belongs to the pair it was requested for
// and to the records those names resolved to: a changed pick, or a changed newest record of either picked file
// (for example after deleting it), drops the result and revokes a request in flight.
const pickedIdentity = computed(() => {
  const newest = (name: string) => analysisHistory.value.find(a => (a.filename || 'inline') === name)?.id ?? ''
  return [file1.value, file2.value, newest(file1.value), newest(file2.value)].join('\u0000')
})
watch(pickedIdentity, () => {
  latestCompare.invalidate()
  comparison.value = null
})

async function runCompare(): Promise<void> {
  const token = latestCompare.begin()
  const result = await compareCode(file1.value, file2.value)
  if (latestCompare.isCurrent(token)) comparison.value = result
}

onMounted(refresh)
</script>
