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
    <h4>
      <Icon name="history" />
      {{ $t('analytics.codebase.intelligence.analysisHistoryTitle') }}
      <button
        class="card-refresh-btn"
        :aria-label="$t('common.refresh')"
        @click="refresh"
      >
        <Icon name="sync-alt" />
      </button>
    </h4>
    <EmptyState
      v-if="!analysisHistory.length"
      compact
      :description="$t('analytics.codebase.intelligence.analysisHistoryEmpty')"
    />
    <div v-else class="history-list">
      <div v-for="entry in analysisHistory" :key="entry.id" class="history-item">
        <div class="history-meta">
          <span class="history-language">{{ entry.language }}</span>
          <span v-if="entry.filename" class="history-filename">{{ entry.filename }}</span>
        </div>
        <div class="history-score" :class="getScoreClass(entry.quality_score)">
          {{ entry.quality_score }}
        </div>
        <div class="history-time">{{ formatTimestamp(entry.timestamp) }}</div>
        <button
          class="history-delete-btn"
          :aria-label="$t('analytics.codebase.intelligence.analysisHistoryDelete')"
          @click="removeEntry(entry.id)"
        >
          <Icon name="trash" />
        </button>
      </div>
    </div>

    <div v-if="trends.length" class="history-trends">
      <h5>{{ $t('analytics.codebase.intelligence.analysisTrendsTitle') }}</h5>
      <div v-for="point in trends" :key="point.date" class="history-trend-row">
        <span>{{ point.date }}</span>
        <span :class="getScoreClass(point.quality_score)">{{ point.quality_score }}</span>
        <span>{{ point.issues_count }}</span>
      </div>
    </div>

    <div v-if="filenames.length > 1" class="history-compare">
      <h5>{{ $t('analytics.codebase.intelligence.analysisCompareTitle') }}</h5>
      <select v-model="file1" :aria-label="$t('analytics.codebase.intelligence.analysisCompareFirst')">
        <option v-for="name in filenames" :key="name" :value="name">{{ name }}</option>
      </select>
      <select v-model="file2" :aria-label="$t('analytics.codebase.intelligence.analysisCompareSecond')">
        <option v-for="name in filenames" :key="name" :value="name">{{ name }}</option>
      </select>
      <button class="history-compare-btn" :disabled="!canCompare" @click="runCompare">
        <Icon name="exchange-alt" />
        {{ $t('analytics.codebase.intelligence.analysisCompareAction') }}
      </button>
      <div v-if="comparison" class="history-compare-result">
        {{ $t('analytics.codebase.intelligence.analysisCompareResult', {
          similarity: comparison.similarity_percent,
          change: comparison.quality_change,
        }) }}
      </div>
    </div>
    <p v-if="error" class="history-error">{{ error }}</p>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import Icon from '@/components/ui/Icon.vue'
import { EmptyState } from '@autobot/ui'
import { useCodeIntelligence } from '@/composables/useCodeIntelligence'
import type { ComparisonResult } from '@/composables/useCodeIntelligence'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { createDateFormatter } from '@/utils/formatHelpers'

const { t } = useI18n()
const { confirm } = useConfirmDialog()
const {
  analysisHistory, trends, error,
  getAnalysisHistory, deleteAnalysis, getTrends, compareCode,
} = useCodeIntelligence()

const file1 = ref('')
const file2 = ref('')
const comparison = ref<ComparisonResult | null>(null)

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
  await Promise.all([getAnalysisHistory(), getTrends()])
}

async function removeEntry(id: string): Promise<void> {
  const message = t('analytics.codebase.intelligence.analysisHistoryConfirmDelete')
  if (!(await confirm({ title: t('common.confirm'), message }))) return
  if (await deleteAnalysis(id)) await getTrends()
}

async function runCompare(): Promise<void> {
  comparison.value = await compareCode(file1.value, file2.value)
}

onMounted(refresh)
</script>

<style scoped>
.analysis-history-section {
  margin-top: var(--spacing-6);
  padding: var(--spacing-5);
  background: rgba(30, 41, 59, 0.4);
  border-radius: var(--radius-xl);
  border: 1px solid rgba(71, 85, 105, 0.3);
}

.analysis-history-section h4 {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  color: var(--text-primary);
  margin-bottom: var(--spacing-4);
  font-size: 1.05em;
  font-weight: 600;
}

.analysis-history-section h4 i { color: var(--chart-blue); }

.analysis-history-section h5 {
  margin: var(--spacing-4) 0 var(--spacing-2);
  color: var(--text-primary);
  font-size: 0.9em;
  font-weight: 600;
}

.history-list {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
  max-height: 300px;
  overflow-y: auto;
}

.history-item {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  padding: var(--spacing-2-5) var(--spacing-3-5);
  background: rgba(17, 24, 39, 0.5);
  border-radius: var(--radius-md);
  transition: background var(--duration-200) var(--ease-out);
}

.history-item:hover { background: rgba(17, 24, 39, 0.8); }

.history-meta {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-0-5);
}

.history-language {
  font-size: 0.85em;
  font-weight: 600;
  color: var(--text-primary);
  text-transform: capitalize;
}

.history-filename {
  font-size: 0.75em;
  color: var(--text-muted);
  font-family: 'JetBrains Mono', 'Fira Code', monospace;
}

.history-score {
  font-size: 1.2em;
  font-weight: 700;
  min-width: 40px;
  text-align: center;
}

.score-high { color: var(--chart-green); }
.score-medium { color: var(--color-warning); }
.score-low { color: var(--color-error); }

.history-time {
  font-size: 0.75em;
  color: var(--text-tertiary);
  white-space: nowrap;
}

.history-delete-btn,
.history-compare-btn {
  background: transparent;
  border: 1px solid rgba(71, 85, 105, 0.5);
  border-radius: var(--radius-md);
  color: var(--text-secondary);
  padding: var(--spacing-1) var(--spacing-2);
  cursor: pointer;
}

.history-compare-btn:disabled { opacity: 0.5; cursor: not-allowed; }

.history-trend-row {
  display: flex;
  justify-content: space-between;
  font-size: 0.8em;
  color: var(--text-secondary);
  padding: var(--spacing-1) 0;
}

.history-compare {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--spacing-2);
}

.history-compare h5 { flex-basis: 100%; }

.history-compare-result {
  flex-basis: 100%;
  font-size: 0.85em;
  color: var(--text-secondary);
}

.history-error {
  margin-top: var(--spacing-3);
  font-size: 0.8em;
  color: var(--color-error);
}
</style>
