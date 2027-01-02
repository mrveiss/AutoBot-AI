<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->

<!-- Issue #1469: Extracted from CodebaseAnalytics.vue — Bug Prediction section (#538) -->
<template>
  <div class="bug-prediction-section analytics-section">
    <AnalyticsSectionHeader
      icon="bug" :completed-at="analysis?.completedAt" :stale="analysis?.stale"
      :title="$t('analytics.codebase.bugPrediction.title')"
      :count="analysis ? `(${$t('analytics.codebase.shared.filesNeedAttention', { count: atRiskCount }, atRiskCount)})` : ''"
      :loading="loading"
      :refresh-reason="scanReason"
      :export-reason="analysis ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
      @refresh="emit('refresh')"
      @export="(fmt) => emit('export', fmt)"
    >
      <template #actions>
        <SectionButton
          class="section-scan-btn"
          icon="search"
          :label="$t('analytics.codebase.sectionHeader.newScan')"
          :reason="scanReason"
          :disabled="loading"
          @click="emit('scan')"
        />
      </template>
    </AnalyticsSectionHeader>

    <!-- Loading State -->
    <div v-if="loading" class="loading-state">
      <Icon name="spinner" class="animate-spin" />
      <span v-if="taskCurrentStep">{{ taskCurrentStep }}</span>
      <span v-else>{{ $t('analytics.codebase.bugPrediction.analyzing') }}</span>
      <div v-if="taskProgress" class="mini-progress">
        <div class="mini-progress-bar" :style="{ width: taskProgress + '%' }"></div>
      </div>
    </div>

    <!-- Interrupted State -->
    <div v-if="!loading && wasInterrupted" class="interrupted-state">
      <Icon name="info-circle" />
      {{ $t('analytics.codebase.bugPrediction.interrupted') }}
      <button @click="emit('scan')" class="rerun-btn" :disabled="!!scanReason" :title="scanReason || undefined">
        <Icon name="redo" /> {{ $t('analytics.codebase.actions.retry') }}
      </button>
    </div>

    <SectionStatus v-else-if="!loading && error" :error="error" :has-content="!!analysis?.files.length" @retry="scanFailed ? emit('scan') : emit('refresh')" />

    <!-- Analysis Results -->
    <div v-if="analysis && analysis.files.length > 0">
      <p v-if="analysis.partial" class="partial-coverage" role="status">
        <Icon name="exclamation-triangle" />
        {{ $t('analytics.codebase.bugPrediction.partialCoverage', {
          analyzed: analysis.analyzed_files.toLocaleString(),
          total: analysis.total_files.toLocaleString(),
        }) }}
      </p>

      <div class="summary-cards">
        <div class="summary-card total">
          <div class="summary-value">{{ analysis.analyzed_files }}</div>
          <div class="summary-label">{{ $t('analytics.codebase.bugPrediction.filesAnalyzed') }}</div>
        </div>
        <div
          class="summary-card critical"
          :class="{ clickable: analysis.high_risk_count > 0 }"
          @click="analysis.high_risk_count > 0 && setFilter('high')"
        >
          <div class="summary-value">{{ analysis.high_risk_count }}</div>
          <div class="summary-label">{{ $t('analytics.codebase.bugPrediction.highRisk') }}</div>
        </div>
        <div class="summary-card warning clickable" @click="setFilter('medium')">
          <div class="summary-value">{{ mediumRiskCount }}</div>
          <div class="summary-label">{{ $t('analytics.codebase.bugPrediction.mediumRisk') }}</div>
        </div>
        <div class="summary-card success clickable" @click="setFilter('low')">
          <div class="summary-value">{{ lowRiskCount }}</div>
          <div class="summary-label">{{ $t('analytics.codebase.bugPrediction.lowRisk') }}</div>
        </div>
      </div>

      <!-- Top Risk Factors Summary -->
      <div v-if="topRiskFactors.length > 0" class="top-risk-factors-summary">
        <h4>
          <Icon name="exclamation-circle" />
          {{ $t('analytics.codebase.bugPrediction.topIssues') }}
        </h4>
        <div class="risk-factors-grid">
          <div
            v-for="factor in topRiskFactors"
            :key="factor.name"
            class="risk-factor-card"
            :class="factor.severity"
          >
            <div class="factor-icon">
              <Icon :name="getRiskFactorIcon(factor.name)" />
            </div>
            <div class="factor-details">
              <div class="factor-name">{{ formatFactorName(factor.name) }}</div>
              <div class="factor-count">{{ $t('analytics.codebase.shared.filesAffected', { count: factor.count }, factor.count) }}</div>
              <div class="factor-description">{{ getRiskFactorDescription(factor.name) }}</div>
            </div>
          </div>
        </div>
      </div>

      <!-- Risk Filter Tabs -->
      <div class="risk-filter-tabs">
        <button
          :class="{ active: activeFilter === 'all' }"
          @click="activeFilter = 'all'"
        >
          {{ $t('analytics.codebase.shared.filterAll', { count: analysis.files.length }) }}
        </button>
        <button
          :class="{ active: activeFilter === 'high' }"
          @click="activeFilter = 'high'"
          :disabled="analysis.high_risk_count === 0"
        >
          {{ $t('analytics.codebase.shared.filterHigh', { count: analysis.high_risk_count }) }}
        </button>
        <button
          :class="{ active: activeFilter === 'medium' }"
          @click="activeFilter = 'medium'"
        >
          {{ $t('analytics.codebase.shared.filterMedium', { count: mediumRiskCount }) }}
        </button>
        <button
          :class="{ active: activeFilter === 'low' }"
          @click="activeFilter = 'low'"
        >
          {{ $t('analytics.codebase.shared.filterLow', { count: lowRiskCount }) }}
        </button>
      </div>

      <!-- Files List with Detailed Info -->
      <div class="risk-files-list detailed">
        <h4>
          <Icon name="file-code" />
          {{
            activeFilter === 'all'
              ? $t('analytics.codebase.shared.analyzedFiles')
              : $t('analytics.codebase.shared.riskFiles', { risk: $t('analytics.codebase.shared.' + activeFilter) })
          }}
          <span class="file-count">({{ $t('analytics.codebase.shared.files', { count: filteredFiles.length }, filteredFiles.length) }})</span>
        </h4>

        <div v-if="filteredFiles.length === 0" class="no-files-message">
          <Icon name="check-circle" />
          {{ $t('analytics.codebase.bugPrediction.noFilesInCategory') }}
        </div>

        <div
          v-for="(file, index) in visible('files', filteredFiles)"
          :key="'risk-file-' + index"
          class="risk-file-item"
          :class="[getRiskClass(file.risk_score), { expanded: expandedFiles.has(file.file_path) }]"
        >
          <div class="file-header" @click="toggleFileExpand(file.file_path)">
            <div class="file-info">
              <span class="risk-score-badge" :class="getRiskClass(file.risk_score)">
                {{ file.risk_score.toFixed(0) }}
              </span>
              <span class="file-path">{{ file.file_path }}</span>
              <span class="risk-level-tag" :class="file.risk_level">{{ file.risk_level }}</span>
            </div>
            <div class="expand-icon">
              <Icon :name="expandedFiles.has(file.file_path) ? 'chevron-up' : 'chevron-down'" />
            </div>
          </div>

          <div class="quick-risk-indicators">
            <span
              v-if="file.factors?.complexity >= 80"
              class="indicator high"
              :title="$t('analytics.codebase.risk.highComplexity')"
            >
              <Icon name="project-diagram" />
              {{ $t('analytics.codebase.risk.complex') }}
            </span>
            <span
              v-if="file.factors?.change_frequency >= 80"
              class="indicator warning"
              :title="$t('analytics.codebase.risk.frequentlyChanged')"
            >
              <Icon name="history" />
              {{ $t('analytics.codebase.risk.unstable') }}
            </span>
            <span
              v-if="file.factors?.file_size >= 70"
              class="indicator info"
              :title="$t('analytics.codebase.risk.largeFile')"
            >
              <Icon name="file-alt" />
              {{ $t('analytics.codebase.risk.large') }}
            </span>
            <span
              v-if="file.factors?.bug_history > 0"
              class="indicator critical"
              :title="$t('analytics.codebase.risk.hasBugHistory')"
            >
              <Icon name="bug" />
              {{ $t('analytics.codebase.risk.bugHistory') }}
            </span>
            <span
              v-if="file.factors?.test_coverage === 50"
              class="indicator muted"
              :title="$t('analytics.codebase.risk.noTestsDetected')"
            >
              <Icon name="vial" />
              {{ $t('analytics.codebase.risk.noTests') }}
            </span>
          </div>

          <div v-if="expandedFiles.has(file.file_path)" class="file-details">
            <div class="detail-section">
              <h5>
                <Icon name="chart-bar" />
                {{ $t('analytics.codebase.bugPrediction.riskFactorBreakdown') }}
              </h5>
              <div class="factors-breakdown">
                <div
                  v-for="(value, factor) in file.factors"
                  :key="factor"
                  class="factor-row"
                  :class="{
                    'high-value': value >= 80,
                    'medium-value': value >= 50 && value < 80,
                  }"
                >
                  <div class="factor-label">
                    <Icon :name="getRiskFactorIcon(String(factor))" />
                    {{ formatFactorName(String(factor)) }}
                  </div>
                  <div class="factor-bar-container">
                    <div
                      class="factor-bar"
                      :style="{ width: value + '%' }"
                      :class="getFactorBarClass(value)"
                    ></div>
                  </div>
                  <div class="factor-value">
                    {{ typeof value === 'number' ? value.toFixed(0) : value }}
                  </div>
                </div>
              </div>
            </div>

            <div v-if="file.prevention_tips && file.prevention_tips.length > 0" class="detail-section">
              <h5>
                <Icon name="lightbulb" />
                {{ $t('analytics.codebase.bugPrediction.recommendedFixes') }}
              </h5>
              <ul class="tips-list">
                <li v-for="(tip, tipIndex) in file.prevention_tips" :key="tipIndex">
                  <Icon name="wrench" /> {{ tip }}
                </li>
              </ul>
            </div>

            <div v-if="file.suggested_tests && file.suggested_tests.length > 0" class="detail-section">
              <h5>
                <Icon name="vial" />
                {{ $t('analytics.codebase.bugPrediction.suggestedTests') }}
              </h5>
              <ul class="tests-list">
                <li v-for="(test, testIndex) in file.suggested_tests" :key="testIndex">
                  <Icon name="vial" /> {{ test }}
                </li>
              </ul>
            </div>
          </div>
        </div>

        <TruncationNotice :shown="shown('files', filteredFiles.length)" :total="filteredFiles.length" :step="PAGE_SIZE" @show-more="showMore('files')" />
      </div>

      <div v-if="analysis.timestamp" class="scan-timestamp">
        <Icon name="clock" />
        {{ $t('analytics.codebase.bugPrediction.lastAnalysis') }}:
        {{ formatTimestamp(analysis.timestamp) }}
      </div>
    </div>

    <div
      v-else-if="!loading && !error && !wasInterrupted && analysis && analysis.files.length === 0"
      class="success-state"
    >
      <Icon name="check-circle" />
      {{ $t('analytics.codebase.bugPrediction.noFilesAnalyzed') }}
    </div>

    <EmptyState
      v-else-if="!loading && !error && !wasInterrupted"
      icon="bug"
      :message="$t('analytics.codebase.bugPrediction.noData')"
    />
  </div>
</template>

<script setup lang="ts">
import type { IconName } from '@/components/ui/Icon.vue'
import Icon from '@/components/ui/Icon.vue'
import { ref, computed } from 'vue'
import { useExpansion } from '@/composables/useExpansion'
import { useI18n } from 'vue-i18n'
import EmptyState from '@/components/ui/EmptyState.vue'
import AnalyticsSectionHeader from '@/components/analytics/AnalyticsSectionHeader.vue'
import SectionStatus from '@/components/analytics/SectionStatus.vue'
import SectionButton from '@/components/analytics/SectionButton.vue'
import { useShowMore, ownValue } from '@autobot/ui'
import TruncationNotice from '../TruncationNotice.vue'
import type { BugPredictionFile, BugPredictionResult } from '@/composables/analytics/codeIntelTypes'
import { createDateFormatter } from '@/utils/formatHelpers'

const { t } = useI18n()

const props = defineProps<{
  analysis: BugPredictionResult | null
  loading: boolean
  error: string | null
  wasInterrupted: boolean
  taskCurrentStep?: string | null
  taskProgress?: number
  /** Why a new scan cannot start (no source), or empty. `scanFailed`: the shown failure is a scan's. */
  scanReason?: string
  scanFailed?: boolean
}>()

const emit = defineEmits<{
  refresh: []
  scan: []
  export: [format: 'md' | 'json']
}>()

const PAGE_SIZE = 50
const activeFilter = ref<'all' | 'high' | 'medium' | 'low'>('all')
// #12741: the shared show-more mechanism; the visible count returns to the first page when the
// risk filter or the analysis changes.
const { visible, shown, showMore } = useShowMore(PAGE_SIZE, () => [activeFilter.value, props.analysis])
const fileExpansion = useExpansion<string>()
const expandedFiles = fileExpansion.expanded

// Single pass over the file list to derive all three risk-bucket counts.
// Replaces three separate .filter() traversals that each iterated the full
// array independently on every reactive update.
const riskCounts = computed((): { high: number; medium: number; low: number } => {
  if (!props.analysis) return { high: 0, medium: 0, low: 0 }
  let high = 0, medium = 0, low = 0
  for (const f of props.analysis.files) {
    if (f.risk_score >= 60) high++
    else if (f.risk_score >= 40) medium++
    else low++
  }
  return { high, medium, low }
})

const mediumRiskCount = computed(() => riskCounts.value.medium)
const lowRiskCount = computed(() => riskCounts.value.low)
const atRiskCount = computed(() => riskCounts.value.high + riskCounts.value.medium)

const filteredFiles = computed((): BugPredictionFile[] => {
  if (!props.analysis) return []
  const files = props.analysis.files
  let filtered: BugPredictionFile[]

  switch (activeFilter.value) {
    case 'high':
      filtered = files.filter((f) => f.risk_score >= 60)
      break
    case 'medium':
      filtered = files.filter((f) => f.risk_score >= 40 && f.risk_score < 60)
      break
    case 'low':
      filtered = files.filter((f) => f.risk_score < 40)
      break
    default:
      filtered = [...files]
  }
  return filtered.sort((a, b) => b.risk_score - a.risk_score)
})

interface TopRiskFactor {
  name: string
  count: number
  severity: 'critical' | 'high' | 'medium' | 'low'
}

const topRiskFactors = computed((): TopRiskFactor[] => {
  if (!props.analysis) return []
  const counts: Record<string, number> = {
    complexity: 0, change_frequency: 0, file_size: 0, bug_history: 0, test_coverage: 0,
  }
  for (const file of props.analysis.files) {
    if (!file.factors) continue
    if (file.factors.complexity >= 80) counts.complexity++
    if (file.factors.change_frequency >= 80) counts.change_frequency++
    if (file.factors.file_size >= 70) counts.file_size++
    if (file.factors.bug_history > 0) counts.bug_history++
    if (file.factors.test_coverage === 50) counts.test_coverage++
  }
  return Object.entries(counts)
    .filter(([, count]) => count > 0)
    .map(([name, count]) => ({
      name,
      count,
      severity: getSeverityForFactor(name, count),
    }))
    .sort((a, b) => b.count - a.count)
})

function setFilter(filter: 'high' | 'medium' | 'low'): void {
  activeFilter.value = activeFilter.value === filter ? 'all' : filter
}

function toggleFileExpand(filePath: string): void {
  fileExpansion.toggle(filePath)
}

function getSeverityForFactor(
  factor: string,
  count: number
): 'critical' | 'high' | 'medium' | 'low' {
  if (factor === 'bug_history' && count > 0) return 'critical'
  if (count > 50) return 'high'
  if (count > 20) return 'medium'
  return 'low'
}

function getRiskFactorIcon(factor: string): IconName {
  const icons: Record<string, IconName> = {
    complexity: 'project-diagram',
    change_frequency: 'history',
    file_size: 'file-alt',
    bug_history: 'bug',
    test_coverage: 'vial',
    dependency_count: 'sitemap',
  }
  return ownValue(icons, factor, 'exclamation-circle')
}

function getRiskFactorDescription(factor: string): string {
  const descriptions: Record<string, string> = {
    complexity: t('analytics.codebase.bugPrediction.factors.complexity'),
    change_frequency: t('analytics.codebase.bugPrediction.factors.changeFrequency'),
    file_size: t('analytics.codebase.bugPrediction.factors.fileSize'),
    bug_history: t('analytics.codebase.bugPrediction.factors.bugHistory'),
    test_coverage: t('analytics.codebase.bugPrediction.factors.testCoverage'),
    dependency_count: t('analytics.codebase.bugPrediction.factors.dependencyCount'),
  }
  return ownValue(descriptions, factor, t('analytics.codebase.bugPrediction.factors.default'))
}

function getRiskClass(riskScore: number): string {
  if (riskScore >= 80) return 'item-critical'
  if (riskScore >= 60) return 'item-warning'
  if (riskScore >= 40) return 'item-info'
  return 'item-success'
}

function getFactorBarClass(value: number): string {
  if (value >= 80) return 'bar-critical'
  if (value >= 50) return 'bar-warning'
  return 'bar-ok'
}

function formatFactorName(factor: string): string {
  return factor.replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase())
}

const formatTimestamp = createDateFormatter({ emptyText: 'Unknown' })
</script>

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>

<style scoped>
.bug-prediction-section {
  margin-top: var(--spacing-8);
  padding: var(--spacing-6);
  background: var(--bg-card);
  border-radius: var(--radius-xl);
  border: 1px solid var(--border-default);
  contain: layout style;}

/* Risk Files List */
.bug-prediction-section .risk-files-list {
  margin-top: var(--spacing-5);
}

.bug-prediction-section .risk-files-list h4 {
  color: var(--text-secondary);
  font-size: 1em;
  margin-bottom: var(--spacing-3);
  font-weight: 600;
}

.bug-prediction-section .list-item {
  padding: var(--spacing-4);
  background: var(--bg-secondary);
  border-radius: var(--radius-lg);
  margin-bottom: var(--spacing-3);
  border-left: 4px solid var(--text-tertiary);
  transition: all var(--duration-200) var(--ease-out);
}

.bug-prediction-section .list-item:hover {
  background: var(--bg-tertiary);
}

.bug-prediction-section .list-item.item-critical {
  border-left-color: var(--color-error);
}

.bug-prediction-section .list-item.item-warning {
  border-left-color: var(--color-warning);
}

.bug-prediction-section .list-item.item-info {
  border-left-color: var(--chart-blue);
}

.bug-prediction-section .list-item.item-success {
  border-left-color: var(--chart-green);
}

.bug-prediction-section .item-header {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  margin-bottom: var(--spacing-2-5);
  flex-wrap: wrap;
}

.bug-prediction-section .risk-badge {
  padding: var(--spacing-1) var(--spacing-2-5);
  border-radius: var(--radius-default);
  font-weight: 600;
  font-size: 0.85em;
  min-width: 50px;
  text-align: center;
}

.bug-prediction-section .risk-badge.item-critical {
  background: var(--bad-bg);
  color: var(--bad-fg);
}

.bug-prediction-section .risk-badge.item-warning {
  background: var(--warn-bg);
  color: var(--warn-fg);
}

.bug-prediction-section .risk-badge.item-info {
  background: var(--info-bg);
  color: var(--info-fg);
}

.bug-prediction-section .risk-badge.item-success {
  background: var(--ok-bg);
  color: var(--ok-fg);
}

.bug-prediction-section .item-path {
  color: var(--text-secondary);
  font-family: 'Monaco', 'Menlo', monospace;
  font-size: 0.9em;
  flex: 1;
  word-break: break-all;
}

.bug-prediction-section .risk-level-badge {
  padding: var(--spacing-0-5) var(--spacing-2);
  border-radius: var(--radius-default);
  font-size: 0.75em;
  text-transform: uppercase;
  font-weight: 600;
}

.bug-prediction-section .risk-level-badge.critical {
  background: var(--bad-bg);
  color: var(--bad-fg);
}

.bug-prediction-section .risk-level-badge.high {
  background: var(--warn-bg);
  color: var(--warn-fg);
}

.bug-prediction-section .risk-level-badge.medium {
  background: var(--info-bg);
  color: var(--info-fg);
}

.bug-prediction-section .risk-level-badge.low {
  background: var(--ok-bg);
  color: var(--ok-fg);
}

/* Risk Factors */
.bug-prediction-section .risk-factors {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-2);
  margin-bottom: var(--spacing-2-5);
}

.bug-prediction-section .factor-badge {
  padding: 3px 8px;
  background: var(--idle-bg);
  border-radius: var(--radius-default);
  font-size: 0.8em;
  color: var(--idle-fg);
}

/* Prevention Tips */
.bug-prediction-section .prevention-tips {
  display: flex;
  align-items: flex-start;
  gap: var(--spacing-2);
  padding: var(--spacing-2-5) var(--spacing-3);
  background: var(--bg-tertiary);
  border-radius: var(--radius-md);
  border: 1px solid var(--border-default);
}

.bug-prediction-section .prevention-tips .icon {
  color: var(--warn-fg);
  margin-top: var(--spacing-0-5);
}

.bug-prediction-section .prevention-tips span {
  color: var(--text-secondary);
  font-size: 0.85em;
  line-height: 1.4;
}

/* Enhanced Bug Prediction Styles */
.summary-card.clickable { cursor: pointer; transition: transform 0.2s; }
.summary-card.clickable:hover { transform: translateY(-2px); }
.top-risk-factors-summary { margin: var(--spacing-5) var(--spacing-0); padding: var(--spacing-4); background: var(--bg-tertiary); border-radius: var(--radius-xl); border: 1px solid var(--dot-bad); }
.top-risk-factors-summary h4 { color: var(--alert-text); font-size: 1em; margin-bottom: var(--spacing-4); display: flex; align-items: center; gap: var(--spacing-2); }
.top-risk-factors-summary h4 .icon { color: var(--alert-text); }
.risk-factors-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: var(--spacing-3); }
.risk-factor-card { display: flex; align-items: flex-start; gap: var(--spacing-3); padding: var(--spacing-3-5); background: var(--bg-secondary); border-radius: var(--radius-lg); border-left: 3px solid var(--text-tertiary); }
.risk-factor-card.critical { border-left-color: var(--color-error); }
.risk-factor-card.high { border-left-color: var(--chart-orange); }
.risk-factor-card.medium { border-left-color: var(--color-warning); }
.risk-factor-card .factor-icon { width: 36px; height: 36px; display: flex; align-items: center; justify-content: center; background: var(--bg-tertiary); border-radius: var(--radius-lg); }
.risk-factor-card .factor-icon .icon { width: 1.1em; height: 1.1em; color: var(--text-muted); }
.risk-factor-card.critical .factor-icon .icon { color: var(--alert-text); }
.risk-factor-card.high .factor-icon .icon { color: var(--warn-fg); }
.risk-factor-card .factor-details { flex: 1; }
.risk-factor-card .factor-name { color: var(--text-primary); font-weight: 600; font-size: 0.95em; margin-bottom: var(--spacing-1); }
.risk-factor-card .factor-count { color: var(--warn-fg); font-size: 0.85em; font-weight: 500; margin-bottom: var(--spacing-1); }
.risk-factor-card .factor-description { color: var(--text-muted); font-size: 0.8em; line-height: 1.4; }
.risk-filter-tabs { display: flex; gap: var(--spacing-2); margin: var(--spacing-5) var(--spacing-0) var(--spacing-4); flex-wrap: wrap; }
.risk-filter-tabs button { padding: var(--spacing-2) var(--spacing-4); border: 1px solid var(--border-default); background: var(--bg-card); color: var(--text-primary); border-radius: var(--radius-md); font-size: 0.85em; cursor: pointer; transition: all 0.2s; }
.risk-filter-tabs button:hover:not(:disabled) { background: var(--bg-tertiary); color: var(--text-primary); }
.risk-filter-tabs button.active { background: var(--bg-tertiary); border-color: var(--color-primary); color: var(--text-primary); }
.risk-filter-tabs button:disabled { opacity: 0.5; cursor: not-allowed; }
.risk-files-list.detailed h4 { display: flex; align-items: center; gap: var(--spacing-2); color: var(--text-secondary); margin-bottom: var(--spacing-3); }
.risk-files-list.detailed h4 .file-count { color: var(--text-tertiary); font-weight: normal; font-size: 0.9em; }
.risk-files-list .no-files-message { padding: var(--spacing-5); text-align: center; color: var(--ok-fg); background: var(--ok-bg); border-radius: var(--radius-lg); }
.risk-file-item { background: var(--bg-secondary); border-radius: var(--radius-lg); margin-bottom: var(--spacing-2-5); border-left: 4px solid var(--text-tertiary); overflow: hidden; transition: all 0.2s; }
.risk-file-item.item-critical { border-left-color: var(--color-error); }
.risk-file-item.item-warning { border-left-color: var(--color-warning); }
.risk-file-item.item-info { border-left-color: var(--chart-blue); }
.risk-file-item.item-success { border-left-color: var(--chart-green); }
.risk-file-item.expanded { background: var(--bg-tertiary); }
.risk-file-item .file-header { display: flex; align-items: center; justify-content: space-between; padding: var(--spacing-3) var(--spacing-4); cursor: pointer; transition: background 0.2s; }
.risk-file-item .file-header:hover { background: var(--bg-tertiary); }
.risk-file-item .file-info { display: flex; align-items: center; gap: var(--spacing-2-5); flex: 1; flex-wrap: wrap; }
.risk-file-item .risk-score-badge { padding: var(--spacing-1) var(--spacing-2-5); border-radius: var(--radius-default); font-weight: 700; font-size: 0.85em; min-width: 40px; text-align: center; }
.risk-file-item .risk-score-badge.item-critical { background: var(--bad-bg); color: var(--bad-fg); }
.risk-file-item .risk-score-badge.item-warning { background: var(--warn-bg); color: var(--warn-fg); }
.risk-file-item .risk-score-badge.item-info { background: var(--info-bg); color: var(--info-fg); }
.risk-file-item .risk-score-badge.item-success { background: var(--ok-bg); color: var(--ok-fg); }
.risk-file-item .file-path { color: var(--text-secondary); font-family: monospace; font-size: 0.85em; flex: 1; word-break: break-all; }
.risk-file-item .risk-level-tag { padding: var(--spacing-0-5) var(--spacing-2); border-radius: var(--radius-default); font-size: 0.7em; text-transform: uppercase; font-weight: 600; }
.risk-file-item .risk-level-tag.critical { background: var(--bad-bg); color: var(--bad-fg); }
.risk-file-item .risk-level-tag.high { background: var(--warn-bg); color: var(--warn-fg); }
.risk-file-item .risk-level-tag.medium { background: var(--info-bg); color: var(--info-fg); }
.risk-file-item .risk-level-tag.low, .risk-file-item .risk-level-tag.minimal { background: var(--ok-bg); color: var(--ok-fg); }
.risk-file-item .expand-icon { color: var(--text-tertiary); padding: var(--spacing-1) var(--spacing-2); }
.quick-risk-indicators { display: flex; flex-wrap: wrap; gap: var(--spacing-1-5); padding: var(--spacing-0) var(--spacing-4) var(--spacing-3); }
.quick-risk-indicators .indicator { display: flex; align-items: center; gap: var(--spacing-1); padding: 3px 8px; border-radius: var(--radius-default); font-size: 0.75em; font-weight: 500; }
.quick-risk-indicators .indicator.critical { background: var(--bad-bg); color: var(--bad-fg); }
.quick-risk-indicators .indicator.high { background: var(--warn-bg); color: var(--warn-fg); }
.quick-risk-indicators .indicator.warning { background: var(--warn-bg); color: var(--warn-fg); }
.quick-risk-indicators .indicator.info { background: var(--info-bg); color: var(--info-fg); }
.quick-risk-indicators .indicator.muted { background: var(--idle-bg); color: var(--idle-fg); }
.file-details { padding: var(--spacing-4); background: var(--bg-tertiary); border-top: 1px solid var(--border-default); }
.file-details .detail-section { margin-bottom: var(--spacing-4); }
.file-details .detail-section:last-child { margin-bottom: var(--spacing-0); }
.file-details h5 { color: var(--text-secondary); font-size: 0.9em; margin-bottom: var(--spacing-2-5); display: flex; align-items: center; gap: var(--spacing-1-5); }
.file-details h5 .icon { color: var(--text-tertiary); }
.factors-breakdown { display: flex; flex-direction: column; gap: var(--spacing-2); }
.factor-row { display: flex; align-items: center; gap: var(--spacing-3); }
.factor-row .factor-label { width: 140px; color: var(--text-muted); font-size: 0.85em; display: flex; align-items: center; gap: var(--spacing-1-5); }
.factor-row .factor-label .icon { width: 16px; height: 16px; color: var(--text-tertiary); }
.factor-row.high-value .factor-label { color: var(--alert-text); }
.factor-row.high-value .factor-label .icon { color: var(--alert-text); }
.factor-row.medium-value .factor-label { color: var(--warn-fg); }
.factor-row .factor-bar-container { flex: 1; height: 8px; background: var(--bar-track); border-radius: var(--radius-default); overflow: hidden; }
.factor-row .factor-bar { height: 100%; border-radius: var(--radius-default); transition: width 0.3s; }
.factor-row .factor-bar.bar-critical { background: var(--color-error); }
.factor-row .factor-bar.bar-warning { background: var(--color-warning); }
.factor-row .factor-bar.bar-ok { background: var(--color-success); }
.factor-row .factor-value { width: 40px; text-align: right; font-weight: 600; font-size: 0.85em; color: var(--text-secondary); }
.factor-row.high-value .factor-value { color: var(--alert-text); }
.factor-row.medium-value .factor-value { color: var(--warn-fg); }
.tips-list, .tests-list { list-style: none; padding: var(--spacing-0); margin: var(--spacing-0); }
.tips-list li, .tests-list li { display: flex; align-items: flex-start; gap: var(--spacing-2-5); padding: var(--spacing-2-5) var(--spacing-3); background: var(--bg-secondary); border-radius: var(--radius-md); margin-bottom: var(--spacing-1-5); font-size: 0.85em; line-height: 1.4; }
.tips-list li .icon { color: var(--warn-fg); margin-top: var(--spacing-0-5); }
.tips-list li { color: var(--text-secondary); border-left: 3px solid var(--color-warning-light); }
.tests-list li .icon { color: var(--text-secondary); margin-top: var(--spacing-0-5); }
.tests-list li { color: var(--text-secondary); border-left: 3px solid var(--chart-purple-light); }

/* Issue #538: Code Intelligence Scores Section */

</style>
