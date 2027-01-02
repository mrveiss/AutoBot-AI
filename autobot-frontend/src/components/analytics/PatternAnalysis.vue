<template>
  <div class="pattern-analysis-section analytics-section">
    <AnalyticsSectionHeader
      icon="puzzle-piece"
      :title="$t('analytics.patterns.title')" :completed-at="reportTime?.completedAt || undefined" :stale="reportTime?.stale" :state="reportTime?.error || ''"
      :count="totalPatterns > 0 ? `(${$t('analytics.patterns.patternsCount', { count: totalPatterns })})` : ''"
      :loading="loading"
      :export-reason="hasResults ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
      @refresh="loadCachedData"
      @export="(fmt) => emit('export', fmt)"
    >
      <template #actions>
        <SectionButton
          variant="primary"
          class="section-scan-btn"
          icon="search"
          :label="analyzing ? $t('analytics.patterns.analyzing') : $t('analytics.patterns.analyzePatterns')"
          :loading="analyzing"
          :reason="rootPath ? '' : $t('analytics.codebase.sectionHeader.needsSourcePath')"
          @click="runAnalysis"
        />
      </template>
    </AnalyticsSectionHeader>

    <!-- Progress Bar (shown above results while analyzing) -->
    <div v-if="analyzing" class="loading-state">
      <Icon name="spinner" class="animate-spin" />
      <span v-if="taskStatus">{{ taskStatus.current_step || $t('analytics.patterns.analyzingCode') }}</span>
      <span v-else>{{ $t('analytics.patterns.startingAnalysis') }}</span>
      <div v-if="taskStatus?.progress" class="mini-progress">
        <div class="mini-progress-bar" :style="{ width: taskStatus.progress + '%' }"></div>
      </div>
      <span v-if="taskStatus?.partial_results?.files_processed" class="files-progress">
        {{ $t('analytics.codebase.shared.filesProgress', { done: taskStatus.partial_results.files_processed, total: taskStatus.partial_results.total_files }) }}
      </span>
    </div>

    <!-- Interrupted State (#1250) -->
    <div v-if="!analyzing && wasInterrupted" class="interrupted-state">
      <Icon name="info-circle" />
      {{ $t('analytics.patterns.interrupted') }}
      <BaseButton variant="primary" size="sm" :disabled="!rootPath" @click="runAnalysis">
        <Icon name="redo" /> {{ $t('analytics.patterns.rerunAnalysis') }}
      </BaseButton>
      <button @click="dismissError" class="dismiss-btn">
        <Icon name="times" /> {{ $t('analytics.patterns.dismiss') }}
      </button>
    </div>

    <!-- Error State -->
    <EmptyState
      v-if="!analyzing && !wasInterrupted && error"
      :title="$t('analytics.patterns.errorTitle')"
      :description="error"
    >
      <template #icon><Icon name="exclamation-triangle" /></template>
      <template #actions>
        <button @click="retryFailed" class="retry-btn"><Icon name="redo" /> {{ $t('analytics.codebase.actions.retry') }}</button>
        <button @click="dismissError" class="dismiss-btn"><Icon name="times" /> {{ $t('analytics.patterns.dismiss') }}</button>
      </template>
    </EmptyState>

    <!-- Results (shown alongside progress bar when partial results arrive) -->
    <div v-if="hasResults" class="section-content">
      <SectionStatus v-for="(text, index) in skippedStepSentences(analysisReport?.skipped_steps)" :key="index" :error="text" has-content verbatim :retryable="false" note />
      <div class="pattern-summary-cards">
        <div class="summary-card">
          <div class="summary-value">{{ analysisReport?.analysis_summary?.files_analyzed || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.patterns.filesAnalyzed') }}</div>
        </div>
        <div class="summary-card">
          <div class="summary-value">{{ totalPatterns }}</div>
          <div class="summary-label">{{ $t('analytics.patterns.patternsFound') }}</div>
        </div>
        <div class="summary-card">
          <div class="summary-value">{{ analysisReport?.analysis_summary?.potential_loc_reduction || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.patterns.locReduction') }}</div>
        </div>
        <div class="summary-card" :class="'grade-' + (analysisReport?.analysis_summary?.complexity_score || 'N').toLowerCase()">
          <div class="summary-value">{{ analysisReport?.analysis_summary?.complexity_score || 'N/A' }}</div>
          <div class="summary-label">{{ $t('analytics.patterns.complexityGrade') }}</div>
        </div>
      </div>

      <!-- Severity Distribution -->
      <div v-if="Object.keys(severityCounts).length > 0" class="severity-distribution">
        <span v-for="(count, severity) in severityCounts" :key="severity" :class="'severity-badge severity-' + severity">
          {{ severity }}: {{ count }}
        </span>
      </div>

      <!-- Duplicate Patterns Section -->
      <div v-if="duplicatePatterns.length > 0" class="accordion-group">
        <div class="accordion-header" @click="toggleSection('duplicates')">
          <Icon :name="isSectionExpanded('duplicates') ? 'chevron-down' : 'chevron-right'" />
          <span class="header-title"><Icon name="clone" /> {{ $t('analytics.patterns.duplicateCode') }}</span>
          <span class="header-count">({{ duplicatePatterns.length }})</span>
        </div>
        <div v-show="isSectionExpanded('duplicates')" class="accordion-content">
          <div v-for="(dup, index) in visible('duplicates', duplicatePatterns)" :key="'dup-' + index"
               class="pattern-item" :class="'severity-' + dup.severity">
            <div class="pattern-header">
              <span class="pattern-title">{{ dup.description }}</span>
              <span class="pattern-badge">{{ $t('analytics.codebase.shared.similarPercent', { percent: (dup.similarity_score * 100).toFixed(0) }) }}</span>
            </div>
            <div class="pattern-details">
              <div class="detail-row">
                <Icon name="globe" />
                <span>{{ $t('analytics.patterns.locations', { count: dup.locations?.length || 0 }) }}</span>
              </div>
              <div class="detail-row">
                <Icon name="compress-alt" />
                <span>{{ $t('analytics.patterns.linesSaveable', { count: dup.code_reduction_potential }) }}</span>
              </div>
            </div>
            <div class="pattern-locations">
              <div v-for="(loc, locIdx) in visible('loc-' + index, dup.locations, NESTED_STEP)" :key="locIdx" class="location-item">
                <code>{{ loc.file_path }}:{{ loc.start_line }}</code>
                <span v-if="loc.function_name" class="function-name">{{ loc.function_name }}</span>
              </div>
              <TruncationNotice :shown="shown('loc-' + index, dup.locations?.length ?? 0, NESTED_STEP)" :total="dup.locations?.length ?? 0" :step="NESTED_STEP" @show-more="showMore('loc-' + index, NESTED_STEP)" />
            </div>
            <div class="pattern-suggestion">
              <Icon name="lightbulb" /> {{ dup.suggestion }}
            </div>
          </div>
          <TruncationNotice :shown="shown('duplicates', duplicatePatterns.length)" :total="duplicatePatterns.length" :step="PAGE_SIZE" @show-more="showMore('duplicates')" />
        </div>
      </div>

      <!-- Regex Opportunities Section -->
      <div v-if="regexOpportunities.length > 0" class="accordion-group">
        <div class="accordion-header" @click="toggleSection('regex')">
          <Icon :name="isSectionExpanded('regex') ? 'chevron-down' : 'chevron-right'" />
          <span class="header-title"><Icon name="times" /> {{ $t('analytics.patterns.regexOpportunities') }}</span>
          <span class="header-count">({{ regexOpportunities.length }})</span>
        </div>
        <div v-show="isSectionExpanded('regex')" class="accordion-content">
          <div v-for="(opp, index) in visible('regex', regexOpportunities)" :key="'regex-' + index"
               class="pattern-item" :class="'severity-' + opp.severity">
            <div class="pattern-header">
              <span class="pattern-title">{{ opp.description }}</span>
              <span class="pattern-badge">{{ opp.performance_gain }}</span>
            </div>
            <div class="pattern-location">
              <code>{{ opp.locations?.[0]?.file_path }}:{{ opp.locations?.[0]?.start_line }}</code>
            </div>
            <div class="code-comparison">
              <div class="code-block current">
                <span class="code-label">{{ $t('analytics.patterns.current') }}:</span>
                <pre>{{ truncateCode(opp.current_code) }}</pre>
              </div>
              <div class="code-block suggested">
                <span class="code-label">{{ $t('analytics.patterns.suggested') }}:</span>
                <code>{{ opp.suggested_regex }}</code>
              </div>
            </div>
          </div>
          <TruncationNotice :shown="shown('regex', regexOpportunities.length)" :total="regexOpportunities.length" :step="PAGE_SIZE" @show-more="showMore('regex')" />
        </div>
      </div>

      <!-- Complexity Hotspots Section -->
      <div v-if="complexityHotspots.length > 0" class="accordion-group">
        <div class="accordion-header" @click="toggleSection('complexity')">
          <Icon :name="isSectionExpanded('complexity') ? 'chevron-down' : 'chevron-right'" />
          <span class="header-title"><Icon name="brain" /> {{ $t('analytics.patterns.complexityHotspots') }}</span>
          <span class="header-count">({{ complexityHotspots.length }})</span>
        </div>
        <div v-show="isSectionExpanded('complexity')" class="accordion-content">
          <table class="complexity-table">
            <thead>
              <tr>
                <th>{{ $t('analytics.patterns.location') }}</th>
                <th>{{ $t('analytics.patterns.cc') }}</th>
                <th>{{ $t('analytics.patterns.cognitive') }}</th>
                <th>{{ $t('analytics.patterns.mi') }}</th>
                <th>{{ $t('analytics.patterns.nesting') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(hotspot, index) in visible('complexity', complexityHotspots)" :key="'cx-' + index"
                  :class="'severity-row-' + hotspot.severity">
                <td class="location-cell">
                  <code>{{ formatLocation(hotspot.locations?.[0]) }}</code>
                </td>
                <td class="metric-cell" :class="getMetricClass(hotspot.cyclomatic_complexity, 'cc')">
                  {{ hotspot.cyclomatic_complexity }}
                </td>
                <td class="metric-cell" :class="getMetricClass(hotspot.cognitive_complexity, 'cognitive')">
                  {{ hotspot.cognitive_complexity }}
                </td>
                <td class="metric-cell" :class="getMetricClass(hotspot.maintainability_index, 'mi')">
                  {{ hotspot.maintainability_index.toFixed(1) }}
                </td>
                <td class="metric-cell">{{ hotspot.nesting_depth }}</td>
              </tr>
            </tbody>
          </table>
          <TruncationNotice :shown="shown('complexity', complexityHotspots.length)" :total="complexityHotspots.length" :step="PAGE_SIZE" @show-more="showMore('complexity')" />
        </div>
      </div>

      <!-- Refactoring Suggestions Section -->
      <div v-if="refactoringSuggestions.length > 0" class="accordion-group">
        <div class="accordion-header" @click="toggleSection('refactoring')">
          <Icon :name="isSectionExpanded('refactoring') ? 'chevron-down' : 'chevron-right'" />
          <span class="header-title"><Icon name="magic" /> {{ $t('analytics.patterns.refactoringSuggestions') }}</span>
          <span class="header-count">({{ refactoringSuggestions.length }})</span>
        </div>
        <div v-show="isSectionExpanded('refactoring')" class="accordion-content">
          <div v-for="(suggestion, index) in visible('refactoring', refactoringSuggestions)" :key="'ref-' + index"
               class="refactoring-item" :class="'severity-' + suggestion.severity">
            <div class="refactoring-header">
              <span class="refactoring-title">{{ suggestion.title }}</span>
              <span class="effort-badge" :class="'effort-' + suggestion.estimated_effort.toLowerCase().replace(' ', '-')">
                {{ suggestion.estimated_effort }}
              </span>
            </div>
            <div class="refactoring-description">{{ suggestion.description }}</div>
            <div class="refactoring-benefits">
              <span v-for="(benefit, bIdx) in visible('benefits-' + index, suggestion.benefits, NESTED_STEP)" :key="bIdx" class="benefit-tag">
                {{ benefit }}
              </span>
              <TruncationNotice :shown="shown('benefits-' + index, suggestion.benefits?.length ?? 0, NESTED_STEP)" :total="suggestion.benefits?.length ?? 0" :step="NESTED_STEP" @show-more="showMore('benefits-' + index, NESTED_STEP)" />
            </div>
            <div class="refactoring-impact">
              <span v-if="suggestion.estimated_loc_reduction > 0">
                <Icon name="minus-circle" /> {{ $t('analytics.codebase.shared.locReduction', { count: suggestion.estimated_loc_reduction }) }}
              </span>
              <span v-if="suggestion.estimated_complexity_reduction > 0">
                <Icon name="chart-line" /> {{ $t('analytics.codebase.shared.complexityReduction', { count: suggestion.estimated_complexity_reduction }) }}
              </span>
            </div>
          </div>
          <TruncationNotice :shown="shown('refactoring', refactoringSuggestions.length)" :total="refactoringSuggestions.length" :step="PAGE_SIZE" @show-more="showMore('refactoring')" />
        </div>
      </div>

      <!-- Storage Stats -->
      <div v-if="storageStats" class="storage-stats">
        <Icon name="database" />
        {{ $t('analytics.patterns.patternsInChromaDB', { count: storageStats.total_patterns }) }}
        <button @click="clearStorage" class="clear-btn" :title="$t('analytics.patterns.clearStoredPatterns')">
          <Icon name="trash-alt" />
        </button>
      </div>

      <!-- Timestamp -->
      <div v-if="analysisReport?.analysis_summary?.timestamp" class="scan-timestamp">
        <Icon name="clock" />
        {{ $t('analytics.patterns.lastScan') }}: {{ formatTimestamp(analysisReport.analysis_summary.timestamp) }}
        <span v-if="analysisReport?.analysis_summary?.duration_seconds" class="analysis-time">
          ({{ analysisReport.analysis_summary.duration_seconds.toFixed(1) }}s)
        </span>
      </div>
    </div>

    <!-- Empty State -->
    <EmptyState
      v-if="!analyzing && !wasInterrupted && !error && !hasResults"
      :title="$t('analytics.patterns.noAnalysis')"
      :description="$t('analytics.patterns.emptyHint')"
    >
      <template #icon><Icon name="puzzle-piece" /></template>
    </EmptyState>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import AnalyticsSectionHeader from '@/components/analytics/AnalyticsSectionHeader.vue'
import SectionButton from '@/components/analytics/SectionButton.vue'
import SectionStatus from '@/components/analytics/SectionStatus.vue'
import { skippedStepSentences } from '@/composables/analytics/patternRunNotes'
import type { PatternResults } from '@/composables/analytics/sectionExportData'
import { BaseButton, EmptyState, useShowMore } from '@autobot/ui'
import TruncationNotice from './TruncationNotice.vue'
import { watch, onMounted, reactive } from 'vue'
import { useI18n } from 'vue-i18n'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { type PatternAnalysisReport, type CodeLocation } from '@/composables/usePatternAnalysis'
import { useRetryablePatternAnalysis } from '@/composables/analytics/useRetryablePatternAnalysis'
import { createDateFormatter } from '@/utils/formatHelpers'

const { t } = useI18n()
const { confirm } = useConfirmDialog()

const props = defineProps<{ rootPath: string; autoLoad?: boolean; withSourceId: (url: string) => string }>()

const emit = defineEmits<{
  (e: 'analysis-complete', report: PatternAnalysisReport): void
  (e: 'error', message: string): void
  (e: 'results', results: PatternResults | null): void
  (e: 'export', format: 'md' | 'json'): void
}>()

// Use composable
const {
  loading,
  analyzing,
  error,
  wasInterrupted,
  taskStatus,
  analysisReport,
  duplicatePatterns,
  regexOpportunities,
  complexityHotspots,
  refactoringSuggestions,
  storageStats,
  isSectionExpanded,
  toggleSection,
  totalPatterns,
  severityCounts,
  hasResults,
  analyzePatterns,
  getSummary,
  getDuplicates,
  getRegexOpportunities,
  getComplexityHotspots,
  getRefactoringSuggestions,
  getStorageStats,
  clearStorage: clearStorageApi,
  reset,
  loadCachedData, retryable, retryFailed, dismissError, reportTime
} = useRetryablePatternAnalysis((url: string) => props.withSourceId(url))

// #12741: a capped list is expandable; the notice below it is the control.
const PAGE_SIZE = 20
const NESTED_STEP = 3
const { visible, shown, showMore } = useShowMore(PAGE_SIZE, () => [duplicatePatterns.value, regexOpportunities.value, complexityHotspots.value, refactoringSuggestions.value])

// Track which sections have been loaded (lazy loading)
const sectionsLoaded = reactive({
  duplicates: false,
  regex: false,
  complexity: false,
  refactoring: false
})

// Run full analysis
const runAnalysis = retryable(async () => {
  if (!props.rootPath) return

  const success = await analyzePatterns(undefined, {
    enableRegex: true,
    enableComplexity: true,
    enableDuplicates: true,
    runInBackground: true
  })

  if (success && analysisReport.value) {
    emit('analysis-complete', analysisReport.value)
  }
})

// Clear storage handler
const clearStorage = async () => {
  if (await confirm({ title: t('common.confirm'), message: t('analytics.patterns.confirmClear') })) {
    await clearStorageApi()
    await getStorageStats()
  }
}

// Utility functions
const truncateCode = (code: string, maxLength: number = 100): string => {
  if (!code) return ''
  return code.length > maxLength ? code.substring(0, maxLength) + '...' : code
}

const formatLocation = (loc: CodeLocation | null | undefined): string => {
  if (!loc) return 'N/A'
  let result = `${loc.file_path}:${loc.start_line}`
  if (loc.function_name) result += ` (${loc.function_name})`
  return result
}

const formatTimestamp = createDateFormatter()

const getMetricClass = (value: number, type: string): string => {
  if (type === 'cc') {
    if (value <= 5) return 'metric-good'
    if (value <= 10) return 'metric-moderate'
    if (value <= 20) return 'metric-warning'
    return 'metric-critical'
  }
  if (type === 'cognitive') {
    if (value <= 10) return 'metric-good'
    if (value <= 20) return 'metric-moderate'
    if (value <= 40) return 'metric-warning'
    return 'metric-critical'
  }
  if (type === 'mi') {
    if (value >= 80) return 'metric-good'
    if (value >= 65) return 'metric-moderate'
    if (value >= 50) return 'metric-warning'
    return 'metric-critical'
  }
  return ''
}

// Watch for error
watch(error, (newError) => {
  if (newError) {
    emit('error', newError)
  }
})

// Lazy loading watchers - load section data when expanded
watch(() => isSectionExpanded('duplicates'), async (expanded) => {
  if (expanded && !sectionsLoaded.duplicates && duplicatePatterns.value.length === 0) {
    sectionsLoaded.duplicates = true
    await getDuplicates()
  }
})

watch(() => isSectionExpanded('regex'), async (expanded) => {
  if (expanded && !sectionsLoaded.regex && regexOpportunities.value.length === 0) {
    sectionsLoaded.regex = true
    await getRegexOpportunities()
  }
})

watch(() => isSectionExpanded('complexity'), async (expanded) => {
  if (expanded && !sectionsLoaded.complexity && complexityHotspots.value.length === 0) {
    sectionsLoaded.complexity = true
    await getComplexityHotspots()
  }
})

watch(() => isSectionExpanded('refactoring'), async (expanded) => {
  if (expanded && !sectionsLoaded.refactoring && refactoringSuggestions.value.length === 0) {
    sectionsLoaded.refactoring = true
    await getRefactoringSuggestions()
  }
})

// The page exports what this panel holds (#24514).
watch(
  [analysisReport, duplicatePatterns, regexOpportunities, complexityHotspots, refactoringSuggestions],
  ([report, duplicates, regex, complexity, refactoring]) => {
    emit('results', hasResults.value ? { report, duplicates, regex, complexity, refactoring } : null)
  },
  { immediate: true },
)

// Auto-load on mount - use fast cached loading (Issue #208)
onMounted(async () => {
  if (props.autoLoad) {
    // Fast path: load from cache in parallel
    await loadCachedData()
  }
})

// Watch for path changes
watch(() => props.rootPath, async (newPath) => {
  if (newPath && props.autoLoad) {
    // Reset section loading state when path changes
    sectionsLoaded.duplicates = false
    sectionsLoaded.regex = false
    sectionsLoaded.complexity = false
    sectionsLoaded.refactoring = false
    await getSummary() // not the checkout path: the API takes a relative one
  }
})

// Expose methods for parent component access (Issue #208)
defineExpose({
  runAnalysis, loadCachedData,
  getSummary,
  getDuplicates,
  getRegexOpportunities,
  getComplexityHotspots,
  getRefactoringSuggestions,
  getStorageStats,
  clearStorage,
  reset,
  // State for external access
  loading,
  analyzing,
  error,
  hasResults,
  analysisReport,
})
</script>

<style scoped>
/* Issue #704: Migrated to CSS design tokens */

.pattern-analysis-section {
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  padding: var(--spacing-4);
  margin-bottom: var(--spacing-4);
}

.loading-state {
  padding: var(--spacing-5);
  text-align: center;
  color: var(--text-secondary);
}

.loading-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--spacing-2-5);
}

.mini-progress {
  width: 200px;
  height: 4px;
  background: var(--bg-tertiary);
  border-radius: var(--radius-xs);
  overflow: hidden;
}

.mini-progress-bar {
  height: 100%;
  background: var(--bar);
  transition: width var(--duration-300) var(--ease-in-out);
}

.files-progress {
  font-size: var(--text-xs);
  color: var(--text-secondary);
}

.interrupted-state {
  color: var(--info-fg);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  flex-wrap: wrap;
}

.interrupted-state [data-slot='button'] {
  min-height: var(--btn-height-sm);
}

.dismiss-btn {
  padding: var(--spacing-1) var(--spacing-2);
  background: transparent;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-default);
  color: var(--text-secondary);
  cursor: pointer;
  font-size: var(--text-sm);
  display: inline-flex;
  align-items: center;
  gap: var(--spacing-1);
}

.dismiss-btn:hover {
  border-color: var(--text-secondary);
}

.retry-btn {
  margin-left: var(--spacing-2-5);
  padding: var(--spacing-1) var(--spacing-2);
  background: transparent;
  border: 1px solid currentColor;
  border-radius: var(--radius-default);
  color: inherit;
  cursor: pointer;
}

/* Summary Cards */
.pattern-summary-cards {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: var(--spacing-3);
  margin-bottom: var(--spacing-4);
}

.summary-card {
  background: var(--bg-tertiary);
  padding: var(--spacing-3);
  border-radius: var(--radius-md);
  text-align: center;
}

.summary-value {
  font-size: var(--text-2xl);
  font-weight: var(--font-bold);
  color: var(--text-primary);
}

.summary-label {
  font-size: var(--text-xs);
  color: var(--text-secondary);
  margin-top: var(--spacing-1);
}

.summary-card.grade-a .summary-value { color: var(--ok-fg); }
.summary-card.grade-b .summary-value { color: var(--ok-fg); }
.summary-card.grade-c .summary-value { color: var(--warn-fg); }
.summary-card.grade-d .summary-value { color: var(--alert-text); }

/* Severity Distribution */
.severity-distribution {
  display: flex;
  gap: var(--spacing-2);
  flex-wrap: wrap;
  margin-bottom: var(--spacing-4);
}

.severity-badge {
  padding: var(--spacing-1) var(--spacing-2-5);
  border-radius: var(--radius-full);
  font-size: var(--text-xs);
  font-weight: var(--font-medium);
}

.severity-badge.severity-critical { background: var(--bad-bg); color: var(--bad-fg); }
.severity-badge.severity-high { background: var(--warn-bg); color: var(--warn-fg); }
.severity-badge.severity-medium { background: var(--warn-bg); color: var(--warn-fg); }
.severity-badge.severity-low { background: var(--ok-bg); color: var(--ok-fg); }
.severity-badge.severity-info { background: var(--info-bg); color: var(--info-fg); }

/* Accordion */
.accordion-group {
  margin-bottom: var(--spacing-3);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  overflow: hidden;
}

.accordion-header {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  padding: var(--spacing-2-5) var(--spacing-3-5);
  background: var(--bg-tertiary);
  cursor: pointer;
  user-select: none;
}

.accordion-header:hover {
  background: var(--bg-hover);
}

.header-title {
  flex: 1;
  font-weight: var(--font-medium);
}

.header-count {
  color: var(--text-secondary);
  font-size: var(--text-sm);
}

.accordion-content {
  padding: var(--spacing-3);
  background: var(--bg-secondary);
}

/* Pattern Items */
.pattern-item {
  padding: var(--spacing-3);
  margin-bottom: var(--spacing-2);
  background: var(--bg-tertiary);
  border-radius: var(--radius-md);
  border-left: 3px solid var(--border-default);
}

.pattern-item.severity-critical { border-left-color: var(--color-error); }
.pattern-item.severity-high { border-left-color: var(--chart-orange); }
.pattern-item.severity-medium { border-left-color: var(--color-warning); }
.pattern-item.severity-low { border-left-color: var(--color-success); }

.pattern-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--spacing-2);
}

.pattern-title {
  font-weight: var(--font-medium);
  color: var(--text-primary);
}

.pattern-badge {
  padding: var(--spacing-0-5) var(--spacing-2);
  background: var(--idle-bg);
  color: var(--idle-fg);
  border-radius: var(--radius-full);
  font-size: var(--text-xs);
}

.pattern-details {
  display: flex;
  gap: var(--spacing-4);
  font-size: var(--text-sm);
  color: var(--text-secondary);
  margin-bottom: var(--spacing-2);
}

.detail-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-1);
}

.pattern-locations {
  margin: var(--spacing-2) 0;
}

.location-item {
  font-size: var(--text-xs);
  padding: var(--spacing-0-5) 0;
}

.location-item code {
  color: var(--info-fg);
}

.function-name {
  color: var(--ok-fg);
  margin-left: var(--spacing-2);
}

.pattern-suggestion {
  font-size: var(--text-sm);
  color: var(--ok-fg);
  margin-top: var(--spacing-2);
  padding-top: var(--spacing-2);
  border-top: 1px solid var(--border-default);
}

/* Code Comparison */
.code-comparison {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--spacing-3);
  margin-top: var(--spacing-2);
}

.code-block {
  padding: var(--spacing-2);
  background: var(--code-bg);
  border-radius: var(--radius-default);
  font-size: var(--text-xs);
}

.code-block pre {
  margin: var(--spacing-0);
  white-space: pre-wrap;
  word-break: break-all;
}

.code-label {
  display: block;
  font-size: var(--text-xs);
  color: var(--text-secondary);
  margin-bottom: var(--spacing-1);
}

/* Complexity Table */
.complexity-table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--text-sm);
}

.complexity-table th {
  text-align: left;
  padding: var(--spacing-2);
  background: var(--bg-tertiary);
  color: var(--text-secondary);
  font-weight: var(--font-medium);
}

.complexity-table td {
  padding: var(--spacing-2);
  border-bottom: 1px solid var(--border-default);
}

.location-cell code {
  color: var(--info-fg);
  font-size: var(--text-xs);
}

.metric-cell {
  text-align: center;
  font-weight: var(--font-medium);
}

.metric-good { color: var(--ok-fg); }
.metric-moderate { color: var(--warn-fg); }
.metric-warning { color: var(--warn-fg); }
.metric-critical { color: var(--alert-text); }

/* Refactoring Items */
.refactoring-item {
  padding: var(--spacing-3);
  margin-bottom: var(--spacing-2);
  background: var(--bg-tertiary);
  border-radius: var(--radius-md);
  border-left: 3px solid var(--color-purple);
}

.refactoring-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--spacing-2);
}

.refactoring-title {
  font-weight: var(--font-medium);
  color: var(--text-primary);
}

.effort-badge {
  padding: var(--spacing-0-5) var(--spacing-2);
  border-radius: var(--radius-full);
  font-size: var(--text-xs);
}

.effort-low { background: var(--ok-bg); color: var(--ok-fg); }
.effort-medium { background: var(--warn-bg); color: var(--warn-fg); }
.effort-high { background: var(--warn-bg); color: var(--warn-fg); }
.effort-very-high { background: var(--bad-bg); color: var(--bad-fg); }

.refactoring-description {
  font-size: var(--text-sm);
  color: var(--text-secondary);
  margin-bottom: var(--spacing-2);
}

.refactoring-benefits {
  display: flex;
  gap: var(--spacing-1-5);
  flex-wrap: wrap;
  margin-bottom: var(--spacing-2);
}

.benefit-tag {
  padding: var(--spacing-0-5) var(--spacing-2);
  background: var(--ok-bg);
  color: var(--ok-fg);
  border-radius: var(--radius-full);
  font-size: var(--text-xs);
}

.refactoring-impact {
  font-size: var(--text-xs);
  color: var(--text-secondary);
  display: flex;
  gap: var(--spacing-4);
}

/* Storage Stats */
.storage-stats {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  padding: var(--spacing-2) var(--spacing-3);
  background: var(--bg-tertiary);
  border-radius: var(--radius-default);
  font-size: var(--text-sm);
  color: var(--text-secondary);
  margin-top: var(--spacing-3);
}

.clear-btn {
  margin-left: auto;
  padding: var(--spacing-1) var(--spacing-2);
  background: transparent;
  border: 1px solid var(--color-error);
  color: var(--alert-text);
  border-radius: var(--radius-default);
  cursor: pointer;
  font-size: var(--text-xs);
}

.clear-btn:hover {
  background: var(--color-error-bg);
}

/* Timestamp */
.scan-timestamp {
  margin-top: var(--spacing-3);
  padding-top: var(--spacing-3);
  border-top: 1px solid var(--border-default);
  font-size: var(--text-xs);
  color: var(--text-secondary);
}

.analysis-time {
  margin-left: var(--spacing-2);
  color: var(--ok-fg);
}

/* Responsive */
@media (max-width: 768px) {
  .pattern-summary-cards {
    grid-template-columns: repeat(2, 1fr);
  }

  .code-comparison {
    grid-template-columns: 1fr;
  }
}
</style>
