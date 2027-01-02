<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->

<!-- Issue #1469: Extracted from CodebaseAnalytics.vue — Code Intelligence Scores section (#538,#566) -->
<!-- Issue #3073: Wired HealthScoreGauge, health/quality scores, suggestions, and analysis history -->
<template>
  <div class="code-intelligence-scores-section analytics-section">
    <AnalyticsSectionHeader
      icon="shield-alt"
      :title="$t('analytics.codebase.intelligence.scoresTitle')"
      :loading="securityLoading || performanceLoading || redisLoading || !!healthLoading || !!qualityLoading"
      :export-reason="hasResults ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
      :refresh-reason="scanReason"
      @refresh="emit('refresh-all')"
      @export="(fmt) => emit('export', fmt)"
    />

    <div class="scores-grid">
      <!-- Security Score Card -->
      <div class="score-card security-card">
        <AnalyticsSectionHeader
          icon="shield-alt"
          :level="4"
          :title="$t('analytics.codebase.intelligence.security')"
          :loading="securityLoading"
          :refresh-reason="scanReason"
          :exportable="false"
          @refresh="emit('refresh-security')"
        >
          <template #actions>
            <SectionButton
              class="section-scan-btn"
              icon="search"
              :label="$t('analytics.codebase.sectionHeader.newScan')"
              :reason="scanReason"
              :disabled="securityLoading"
              @click="emit('scan-security')"
            />
          </template>
        </AnalyticsSectionHeader>
        <SectionStatus v-if="securityLoading || securityError" :loading="securityLoading" :error="securityError" :has-content="!!securityScore" @retry="emit('refresh-security')" />
        <div v-if="securityScore" class="score-content">
          <HealthScoreGauge
            :score="securityScore.security_score"
            :grade="securityScore.grade"
            :label="$t('analytics.codebase.intelligence.security')"
            :status-message="securityScore.status_message"
          />
          <div class="score-details">
            <span class="detail-item critical" v-if="securityScore.critical_issues > 0">
              <Icon name="times-circle" /> {{ $t('analytics.codebase.intelligence.criticalCount', { count: securityScore.critical_issues }) }}
            </span>
            <span class="detail-item warning" v-if="securityScore.high_issues > 0">
              <Icon name="exclamation-circle" /> {{ $t('analytics.codebase.intelligence.highCount', { count: securityScore.high_issues }) }}
            </span>
            <span class="detail-item info">
              <Icon name="file-code" /> {{ $t('analytics.codebase.shared.files', { count: securityScore.files_analyzed }, securityScore.files_analyzed) }}
            </span>
          </div>
          <button
            class="view-details-btn"
            @click="toggleSecurityDetails"
            :disabled="securityFindingsLoading"
          >
            <Icon :name="securityFindingsLoading ? 'spinner' : showSecurityDetails ? 'chevron-up' : 'chevron-down'" :spin="securityFindingsLoading" />
            {{
              showSecurityDetails
                ? $t('analytics.codebase.intelligence.hideDetails')
                : $t('analytics.codebase.intelligence.viewDetails')
            }}
          </button>
        </div>
        <div v-else-if="!securityLoading && !securityError" class="score-empty">
          <span>{{ $t('analytics.codebase.intelligence.noScoreData') }}</span>
        </div>
      </div>

      <!-- Performance Score Card -->
      <div class="score-card performance-card">
        <AnalyticsSectionHeader
          icon="tachometer-alt"
          :level="4"
          :title="$t('analytics.codebase.intelligence.performanceLabel')"
          :loading="performanceLoading"
          :exportable="false"
          :refresh-reason="scanReason"
          @refresh="emit('refresh-performance')"
        />
        <SectionStatus v-if="performanceLoading || performanceError" :loading="performanceLoading" :error="performanceError" :has-content="!!performanceScore" @retry="emit('refresh-performance')" />
        <div v-if="performanceScore" class="score-content">
          <HealthScoreGauge
            :score="performanceScore.performance_score"
            :grade="performanceScore.grade"
            :label="$t('analytics.codebase.intelligence.performanceLabel')"
            :status-message="performanceScore.status_message"
          />
          <div class="score-details">
            <span class="detail-item warning" v-if="performanceScore.total_issues > 0">
              <Icon name="exclamation-triangle" /> {{ $t('analytics.codebase.intelligence.issuesCount', { count: performanceScore.total_issues }, performanceScore.total_issues) }}
            </span>
            <span class="detail-item info">
              <Icon name="file-code" /> {{ $t('analytics.codebase.shared.files', { count: performanceScore.files_analyzed }, performanceScore.files_analyzed) }}
            </span>
          </div>
          <button
            class="view-details-btn"
            @click="togglePerformanceDetails"
            :disabled="performanceFindingsLoading"
          >
            <Icon :name="performanceFindingsLoading ? 'spinner' : showPerformanceDetails ? 'chevron-up' : 'chevron-down'" :spin="performanceFindingsLoading" />
            {{
              showPerformanceDetails
                ? $t('analytics.codebase.intelligence.hideDetails')
                : $t('analytics.codebase.intelligence.viewDetails')
            }}
          </button>
        </div>
        <div v-else-if="!performanceLoading && !performanceError" class="score-empty">
          <span>{{ $t('analytics.codebase.intelligence.noScoreData') }}</span>
        </div>
      </div>

      <!-- Redis Health Score Card -->
      <div class="score-card redis-card">
        <AnalyticsSectionHeader
          icon="database"
          :level="4"
          :title="$t('analytics.codebase.intelligence.redisUsage')"
          :loading="redisLoading"
          :exportable="false"
          :refresh-reason="scanReason"
          @refresh="emit('refresh-redis')"
        />
        <SectionStatus v-if="redisLoading || redisError" :loading="redisLoading" :error="redisError" :has-content="!!redisHealth" @retry="emit('refresh-redis')" />
        <div v-if="redisHealth" class="score-content">
          <HealthScoreGauge
            :score="redisHealth.redis_health_score"
            :grade="redisHealth.grade"
            :label="$t('analytics.codebase.intelligence.redisUsage')"
            :status-message="redisHealth.status_message"
          />
          <div class="score-details">
            <span class="detail-item warning" v-if="redisHealth.total_issues > 0">
              <Icon name="exclamation-triangle" /> {{ $t('analytics.codebase.intelligence.issuesCount', { count: redisHealth.total_issues }, redisHealth.total_issues) }}
            </span>
            <span v-if="redisHealth.total_files !== undefined" class="detail-item info">
              <Icon name="file-code" /> {{ $t('analytics.codebase.shared.files', { count: redisHealth.total_files }, redisHealth.total_files) }}
            </span>
          </div>
          <button
            class="view-details-btn"
            @click="toggleRedisDetails"
            :disabled="redisOptimizationsLoading"
          >
            <Icon :name="redisOptimizationsLoading ? 'spinner' : showRedisDetails ? 'chevron-up' : 'chevron-down'" :spin="redisOptimizationsLoading" />
            {{
              showRedisDetails
                ? $t('analytics.codebase.intelligence.hideDetails')
                : $t('analytics.codebase.intelligence.viewDetails')
            }}
          </button>
        </div>
        <div v-else-if="!redisLoading && !redisError" class="score-empty">
          <span>{{ $t('analytics.codebase.intelligence.noScoreData') }}</span>
        </div>
      </div>

      <!-- Health Score Card (#3073) -->
      <div class="score-card health-card">
        <AnalyticsSectionHeader
          icon="heartbeat"
          :level="4"
          :title="$t('analytics.codebase.intelligence.healthScore')"
          :loading="!!healthLoading"
          :exportable="false"
          :refresh-reason="scanReason"
          @refresh="emit('load-health-score')"
        />
        <SectionStatus v-if="healthLoading || healthError" :loading="healthLoading" :error="healthError" :has-content="!!healthScore" @retry="emit('load-health-score')" />
        <div v-if="healthScore" class="score-content">
          <HealthScoreGauge
            :score="healthScore.health_score"
            :grade="getHealthGrade(healthScore.health_score)"
            :label="$t('analytics.codebase.intelligence.healthScore')"
          />
          <div class="score-details">
            <span class="detail-item critical" v-if="healthScore.issues_count.critical > 0">
              <Icon name="times-circle" /> {{ $t('analytics.codebase.intelligence.criticalCount', { count: healthScore.issues_count.critical }) }}
            </span>
            <span class="detail-item warning" v-if="healthScore.issues_count.high > 0">
              <Icon name="exclamation-circle" /> {{ $t('analytics.codebase.intelligence.highCount', { count: healthScore.issues_count.high }) }}
            </span>
            <span class="detail-item info">
              <Icon name="file-code" /> {{ $t('analytics.codebase.shared.files', { count: healthScore.total_files }, healthScore.total_files) }}
            </span>
            <span v-if="healthScore.technical_debt_hours !== undefined" class="detail-item info">
              <Icon name="clock" /> {{ $t('analytics.codebase.intelligence.technicalDebtHours', { hours: healthScore.technical_debt_hours }) }}
            </span>
          </div>
        </div>
        <div v-else-if="!healthLoading && !healthError" class="score-empty">
          <span>{{ $t('analytics.codebase.intelligence.noScoreData') }}</span>
        </div>
      </div>

      <!-- Quality Score Card (#3073) -->
      <div class="score-card quality-card">
        <AnalyticsSectionHeader
          icon="star"
          :level="4"
          :title="$t('analytics.codebase.intelligence.qualityScore')"
          :loading="!!qualityLoading"
          :exportable="false"
          :refresh-reason="scanReason"
          @refresh="emit('load-quality-score')"
        />
        <SectionStatus v-if="qualityLoading || qualityError" :loading="qualityLoading" :error="qualityError" :has-content="!!qualityScore" @retry="emit('load-quality-score')" />
        <div v-if="qualityScore" class="score-content">
          <HealthScoreGauge
            :score="qualityScore.overall_score"
            :grade="qualityScore.grade"
            :label="$t('analytics.codebase.intelligence.qualityScore')"
          />
          <div class="quality-metrics">
            <div class="quality-metric">
              <span class="metric-label">{{ $t('analytics.evolution.metrics.complexity') }}</span>
              <div class="metric-bar">
                <div
                  class="metric-fill"
                  :style="{ width: qualityScore.metrics.complexity + '%' }"
                  :class="getScoreClass(qualityScore.metrics.complexity)"
                ></div>
              </div>
              <span class="metric-value">{{ qualityScore.metrics.complexity }}</span>
            </div>
            <div class="quality-metric">
              <span class="metric-label">{{ $t('analytics.evolution.metrics.maintainability') }}</span>
              <div class="metric-bar">
                <div
                  class="metric-fill"
                  :style="{ width: qualityScore.metrics.maintainability + '%' }"
                  :class="getScoreClass(qualityScore.metrics.maintainability)"
                ></div>
              </div>
              <span class="metric-value">{{ qualityScore.metrics.maintainability }}</span>
            </div>
            <div class="quality-metric">
              <span class="metric-label">{{ $t('analytics.evolution.metrics.documentation') }}</span>
              <div class="metric-bar">
                <div
                  class="metric-fill"
                  :style="{ width: qualityScore.metrics.documentation + '%' }"
                  :class="getScoreClass(qualityScore.metrics.documentation)"
                ></div>
              </div>
              <span class="metric-value">{{ qualityScore.metrics.documentation }}</span>
            </div>
            <div class="quality-metric">
              <span class="metric-label">{{ $t('analytics.codebase.intelligence.metricTesting') }}</span>
              <div class="metric-bar">
                <div
                  class="metric-fill"
                  :style="{ width: qualityScore.metrics.testing + '%' }"
                  :class="getScoreClass(qualityScore.metrics.testing)"
                ></div>
              </div>
              <span class="metric-value">{{ qualityScore.metrics.testing }}</span>
            </div>
            <div class="quality-metric">
              <span class="metric-label">{{ $t('analytics.codebase.intelligence.security') }}</span>
              <div class="metric-bar">
                <div
                  class="metric-fill"
                  :style="{ width: qualityScore.metrics.security + '%' }"
                  :class="getScoreClass(qualityScore.metrics.security)"
                ></div>
              </div>
              <span class="metric-value">{{ qualityScore.metrics.security }}</span>
            </div>
          </div>
          <div v-if="qualityScore.trend" class="quality-trend" :class="'trend-' + qualityScore.trend">
            <Icon :name="qualityScore.trend === 'improving' ? 'arrow-up' : qualityScore.trend === 'declining' ? 'arrow-down' : 'minus'" />
            {{ qualityScore.trend }}
          </div>
        </div>
        <div v-else-if="!qualityLoading && !qualityError" class="score-empty">
          <span>{{ $t('analytics.codebase.intelligence.noScoreData') }}</span>
        </div>
      </div>
    </div>

    <!-- Expandable Security Findings Panel -->
    <div v-if="showSecurityDetails" class="findings-panel security-findings-panel">
      <div class="findings-header">
        <h4>
          <Icon name="shield-alt" />
          {{ $t('analytics.codebase.intelligence.securityFindings') }}
        </h4>
        <span class="findings-count">{{ $t('analytics.codebase.intelligence.findingsCount', { count: securityFindings?.length ?? 0 }, securityFindings?.length ?? 0) }}</span>
      </div>
      <p v-if="fileScopes?.security" class="file-scope" role="status">
        {{ $t('analytics.codebase.intelligence.fileScope', { list: $t(LIST_LABELS.security), file: fileScopes.security }) }}
      </p>
      <div v-if="securityFindingsLoading && !securityFindings?.length" class="findings-loading">
        <Icon name="spinner" class="animate-spin" />
        {{ $t('analytics.codebase.intelligence.loadingSecurityFindings') }}
      </div>
      <SectionStatus v-else :error="securityFindingsError" :has-content="!!securityFindings?.length" @retry="emit('load-security-findings')">
        <div v-if="!securityFindings?.length" class="findings-empty">
        <Icon name="check-circle" />
        {{ $t('analytics.codebase.intelligence.noSecurityVulnerabilities') }}
      </div>
      <div v-else class="findings-list">
        <FindingItem
          v-for="(finding, index) in securityFindings"
          :key="'sec-' + index"
          :severity="finding.severity"
          :type="finding.vulnerability_type"
          :description="finding.description"
          :file-path="finding.file_path"
          :line-start="finding.line_start"
          :recommendation="finding.recommendation"
          :owasp-category="finding.owasp_category"
        />
      </div>
      </SectionStatus>
    </div>

    <!-- Expandable Performance Findings Panel -->
    <div v-if="showPerformanceDetails" class="findings-panel performance-findings-panel">
      <div class="findings-header">
        <h4>
          <Icon name="tachometer-alt" />
          {{ $t('analytics.codebase.intelligence.performanceIssues') }}
        </h4>
        <span class="findings-count">{{ $t('analytics.codebase.intelligence.issuesCount', { count: performanceFindings?.length ?? 0 }, performanceFindings?.length ?? 0) }}</span>
      </div>
      <p v-if="fileScopes?.performance" class="file-scope" role="status">
        {{ $t('analytics.codebase.intelligence.fileScope', { list: $t(LIST_LABELS.performance), file: fileScopes.performance }) }}
      </p>
      <div v-if="performanceFindingsLoading && !performanceFindings?.length" class="findings-loading">
        <Icon name="spinner" class="animate-spin" />
        {{ $t('analytics.codebase.intelligence.loadingPerformanceIssues') }}
      </div>
      <SectionStatus v-else :error="performanceFindingsError" :has-content="!!performanceFindings?.length" @retry="emit('load-performance-findings')">
        <div v-if="!performanceFindings?.length" class="findings-empty">
        <Icon name="check-circle" />
        {{ $t('analytics.codebase.intelligence.noPerformanceIssues') }}
      </div>
      <div v-else class="findings-list">
        <FindingItem
          v-for="(finding, index) in performanceFindings"
          :key="'perf-' + index"
          :severity="finding.severity"
          :type="finding.issue_type"
          :description="finding.description"
          :file-path="finding.file_path"
          :line-start="finding.line_start"
          :recommendation="finding.recommendation"
        />
      </div>
      </SectionStatus>
    </div>

    <!-- Expandable Redis Optimizations Panel -->
    <div v-if="showRedisDetails" class="findings-panel redis-findings-panel">
      <div class="findings-header">
        <h4>
          <Icon name="database" />
          {{ $t('analytics.codebase.intelligence.redisOptimizations') }}
        </h4>
        <span class="findings-count">{{ $t('analytics.codebase.intelligence.suggestionsCount', { count: redisOptimizations?.length ?? 0 }, redisOptimizations?.length ?? 0) }}</span>
      </div>
      <p v-if="fileScopes?.redis" class="file-scope" role="status">
        {{ $t('analytics.codebase.intelligence.fileScope', { list: $t(LIST_LABELS.redis), file: fileScopes.redis }) }}
      </p>
      <div v-if="redisOptimizationsLoading && !redisOptimizations?.length" class="findings-loading">
        <Icon name="spinner" class="animate-spin" />
        {{ $t('analytics.codebase.intelligence.loadingRedisOptimizations') }}
      </div>
      <SectionStatus v-else :error="redisOptimizationsError" :has-content="!!redisOptimizations?.length" @retry="emit('load-redis-optimizations')">
        <div v-if="!redisOptimizations?.length" class="findings-empty">
        <Icon name="check-circle" />
        {{ $t('analytics.codebase.intelligence.noRedisOptimizations') }}
      </div>
      <div v-else class="findings-list">
        <FindingItem
          v-for="(opt, index) in redisOptimizations"
          :key="'redis-' + index"
          :severity="opt.severity"
          :type="opt.optimization_type"
          :description="opt.description"
          :file-path="opt.file_path"
          :line-start="opt.line_start"
          :recommendation="opt.suggestion"
        />
      </div>
      </SectionStatus>
    </div>

    <CodeSuggestionsList :suggestions="suggestions" />
    <CodebaseAnalysisHistoryPanel v-if="userStore.isAdmin" @loaded="(stored) => emit('history', stored)" />

    <EmptyState
      v-if="!rootPath && !securityScore && !performanceScore && !redisHealth"
      icon="shield-alt"
      :message="$t('analytics.codebase.intelligence.noScoresData')"
    />
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import { computed, ref } from 'vue'
import AnalyticsSectionHeader from '@/components/analytics/AnalyticsSectionHeader.vue'
import SectionButton from '@/components/analytics/SectionButton.vue'
import SectionStatus from '@/components/analytics/SectionStatus.vue'
import CodeSuggestionsList from './CodeSuggestionsList.vue'
import { FINDINGS_LIST_LABELS as LIST_LABELS, type FindingsList, type StoredAnalyses } from '@/composables/analytics/resultExports'
import EmptyState from '@/components/ui/EmptyState.vue'
import HealthScoreGauge from '@/components/analytics/HealthScoreGauge.vue'
import CodebaseAnalysisHistoryPanel from './CodebaseAnalysisHistoryPanel.vue'
import FindingItem from './FindingItem.vue'
import { useUserStore } from '@/stores/useUserStore'
import type {
  SecurityScoreResult,
  PerformanceScoreResult,
  RedisHealthResult,
  SecurityFindingDetail,
  PerformanceFindingDetail,
  RedisOptimization,
  CodeHealthScore,
  QualityScore,
  CodeSuggestion,
} from './codebaseIntelligenceScoresTypes'

const props = defineProps<{
  rootPath: string
  securityScore: SecurityScoreResult | null
  securityLoading: boolean
  securityError: string
  securityFindings: SecurityFindingDetail[] | null
  securityFindingsLoading: boolean
  performanceScore: PerformanceScoreResult | null
  performanceLoading: boolean
  performanceError: string
  performanceFindings: PerformanceFindingDetail[] | null
  performanceFindingsLoading: boolean
  redisHealth: RedisHealthResult | null
  redisLoading: boolean
  redisError: string
  redisOptimizations: RedisOptimization[] | null
  redisOptimizationsLoading: boolean
  healthScore: CodeHealthScore | null
  qualityScore: QualityScore | null
  suggestions: CodeSuggestion[]
  healthLoading?: boolean
  healthError?: string
  qualityLoading?: boolean
  qualityError?: string
  securityFindingsError?: string
  performanceFindingsError?: string
  redisOptimizationsError?: string
  /** Why a new security scan cannot start (no source); empty when it can. */
  scanReason?: string
  /** The lists that hold one scanned file's findings, and that file. */
  fileScopes?: Partial<Record<FindingsList, string>>
}>()

const emit = defineEmits<{
  'refresh-all': []
  'refresh-security': []
  'scan-security': []
  'refresh-performance': []
  'refresh-redis': []
  'load-security-findings': []
  'load-performance-findings': []
  'load-redis-optimizations': []
  'load-health-score': []
  'load-quality-score': []
  history: [stored: StoredAnalyses]
  export: [format: 'md' | 'json']
}>()

const hasResults = computed(() =>
  Boolean(props.securityScore || props.performanceScore || props.redisHealth || props.healthScore || props.qualityScore || props.suggestions?.length),
)

const userStore = useUserStore() // the history routes are admin-only (#18748)
const showSecurityDetails = ref(false)
const showPerformanceDetails = ref(false)
const showRedisDetails = ref(false)

function toggleSecurityDetails(): void {
  showSecurityDetails.value = !showSecurityDetails.value
  if (showSecurityDetails.value && !props.securityFindings?.length) {
    emit('load-security-findings')
  }
}

function togglePerformanceDetails(): void {
  showPerformanceDetails.value = !showPerformanceDetails.value
  if (showPerformanceDetails.value && !props.performanceFindings?.length) {
    emit('load-performance-findings')
  }
}

function toggleRedisDetails(): void {
  showRedisDetails.value = !showRedisDetails.value
  if (showRedisDetails.value && !props.redisOptimizations?.length) {
    emit('load-redis-optimizations')
  }
}

function getScoreClass(score: number): string {
  if (score >= 80) return 'score-high'
  if (score >= 60) return 'score-medium'
  return 'score-low'
}

function getHealthGrade(score: number): string {
  if (score >= 90) return 'A+'
  if (score >= 80) return 'A'
  if (score >= 70) return 'B'
  if (score >= 60) return 'C'
  if (score >= 50) return 'D'
  return 'F'
}

</script>

<style scoped src="@/components/analytics/styles/file-scope.css"></style>
<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>

<style scoped>
.code-intelligence-scores-section {
  margin-top: var(--spacing-8);
  padding: var(--spacing-6);
  background: var(--bg-card);
  border-radius: var(--radius-xl);
  border: 1px solid var(--border-default);
  contain: layout style;}

/* Score Cards Grid */
.scores-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: var(--spacing-5);
}

.score-card {
  background: var(--bg-secondary);
  border-radius: var(--radius-xl);
  padding: var(--spacing-5);
  border: 1px solid var(--border-default);
  transition: all var(--duration-200) var(--ease-out);
}

.score-card:hover {
  background: var(--bg-tertiary);
}

.score-card .score-loading {
  display: flex;
  justify-content: center;
  padding: var(--spacing-8);
  color: var(--info-fg);
  font-size: 1.5em;
}

.score-card .score-error {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  padding: var(--spacing-3);
  background: var(--bad-bg);
  border-radius: var(--radius-lg);
  color: var(--bad-fg);
  font-size: 0.85em;
}

.score-card .score-error .icon { color: inherit; }

.score-card .score-content {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
}

.score-card .score-details {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-2);
  justify-content: center;
  margin-top: var(--spacing-2);
}

.score-card .detail-item {
  display: flex;
  align-items: center;
  gap: var(--spacing-1);
  padding: var(--spacing-1) var(--spacing-2-5);
  border-radius: var(--radius-default);
  font-size: 0.8em;
}

.score-card .detail-item.critical {
  background: var(--bad-bg);
  color: var(--bad-fg);
}

.score-card .detail-item.warning {
  background: var(--warn-bg);
  color: var(--warn-fg);
}

.score-card .detail-item.info {
  background: var(--info-bg);
  color: var(--info-fg);
}

.score-card .score-empty {
  display: flex;
  justify-content: center;
  padding: var(--spacing-8);
  color: var(--text-tertiary);
  font-style: italic;
}

/* Quality Metrics (#3073) */
.quality-metrics {
  width: 100%;
  margin-top: var(--spacing-3);
}

.quality-metric {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  margin-bottom: var(--spacing-1-5);
}

.quality-metric .metric-label {
  width: 110px;
  font-size: 0.8em;
  color: var(--text-muted);
  text-align: right;
}

.quality-metric .metric-bar {
  flex: 1;
  height: 6px;
  background: var(--bar-track);
  border-radius: var(--radius-default);
  overflow: hidden;
}

.quality-metric .metric-fill {
  height: 100%;
  border-radius: var(--radius-default);
  transition: width var(--duration-500) var(--ease-out);
}

.quality-metric .metric-fill.score-high { background: var(--chart-green); }
.quality-metric .metric-fill.score-medium { background: var(--color-warning); }
.quality-metric .metric-fill.score-low { background: var(--color-error); }

.quality-metric .metric-value {
  width: 30px;
  font-size: 0.8em;
  color: var(--text-secondary);
  font-weight: 600;
}

.quality-trend {
  margin-top: var(--spacing-2);
  padding: var(--spacing-1) var(--spacing-3);
  border-radius: var(--radius-default);
  font-size: 0.8em;
  font-weight: 500;
  display: flex;
  align-items: center;
  gap: var(--spacing-1);
}

.quality-trend.trend-improving {
  background: var(--ok-bg);
  color: var(--ok-fg);
}

.quality-trend.trend-stable {
  background: var(--info-bg);
  color: var(--info-fg);
}

.quality-trend.trend-declining {
  background: var(--bad-bg);
  color: var(--bad-fg);
}

/* Analysis History Section (#3073, #18748) */
.analysis-history-section {
  margin-top: var(--spacing-6);
  padding: var(--spacing-5);
  background: var(--bg-card);
  border-radius: var(--radius-xl);
  border: 1px solid var(--border-default);
}

.analysis-history-section :deep(h4) {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  color: var(--text-primary);
  margin-bottom: var(--spacing-4);
  font-size: 1.05em;
  font-weight: 600;
}

.analysis-history-section :deep(h4 .icon) { color: var(--info-fg); }

.analysis-history-section :deep(.history-list) {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
  max-height: 300px;
  overflow-y: auto;
}

.analysis-history-section :deep(.history-item) {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  padding: var(--spacing-2-5) var(--spacing-3-5);
  background: var(--bg-secondary);
  border-radius: var(--radius-md);
  transition: background var(--duration-200) var(--ease-out);
}

.analysis-history-section :deep(.history-item:hover) {
  background: var(--bg-tertiary);
}

.analysis-history-section :deep(.history-meta) {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-0-5);
}

.analysis-history-section :deep(.history-language) {
  font-size: 0.85em;
  font-weight: 600;
  color: var(--text-primary);
  text-transform: capitalize;
}

.analysis-history-section :deep(.history-filename) {
  font-size: 0.75em;
  color: var(--text-muted);
  font-family: 'JetBrains Mono', 'Fira Code', monospace;
}

.analysis-history-section :deep(.history-score) {
  font-size: 1.2em;
  font-weight: 700;
  min-width: 40px;
  text-align: center;
}

.analysis-history-section :deep(.history-score.score-high) { color: var(--ok-fg); }
.analysis-history-section :deep(.history-score.score-medium) { color: var(--warn-fg); }
.analysis-history-section :deep(.history-score.score-low) { color: var(--alert-text); }

.analysis-history-section :deep(.history-time) {
  font-size: 0.75em;
  color: var(--text-tertiary);
  white-space: nowrap;
}

/* View Details Button */
.view-details-btn {
  width: 100%;
  margin-top: var(--spacing-3);
  padding: var(--spacing-2) var(--spacing-4);
  background: var(--bg-card);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  color: var(--text-primary);
  font-size: 0.85em;
  font-weight: 500;
  cursor: pointer;
  transition: all var(--duration-200) var(--ease-out);
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-1-5);
}

.view-details-btn:hover:not(:disabled) {
  background: var(--bg-tertiary);
  border-color: var(--border-default);
  color: var(--text-primary);
}

.view-details-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

/* Findings Panel Styles */
.findings-panel {
  margin-top: var(--spacing-4);
  background: var(--bg-card);
  border-radius: var(--radius-xl);
  border: 1px solid var(--border-default);
  overflow: hidden;
  animation: slideDown 0.3s ease-out;
}

@keyframes slideDown {
  from {
    opacity: 0;
    max-height: 0;
    transform: translateY(-10px);
  }
  to {
    opacity: 1;
    max-height: 2000px;
    transform: translateY(0);
  }
}

.findings-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--spacing-4) var(--spacing-5);
  background: var(--bg-tertiary);
  border-bottom: 1px solid var(--border-default);
}

.findings-header h4 {
  margin: var(--spacing-0);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  color: var(--text-primary);
  font-size: 1.1em;
  font-weight: 600;
}

.security-findings-panel .findings-header h4 > .icon { color: var(--alert-text); }
.performance-findings-panel .findings-header h4 > .icon { color: var(--warn-fg); }
.redis-findings-panel .findings-header h4 > .icon { color: var(--info-fg); }

.findings-count {
  padding: var(--spacing-1) var(--spacing-3);
  background: var(--idle-bg);
  border-radius: var(--radius-2xl);
  color: var(--idle-fg);
  font-size: 0.85em;
  font-weight: 500;
}

.findings-loading,
.findings-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-2-5);
  padding: var(--spacing-10) var(--spacing-5);
  color: var(--text-muted);
  font-size: 0.95em;
}

.findings-empty .icon {
  color: var(--ok-fg);
  width: 1.2em; height: 1.2em;
}

.findings-list {
  padding: var(--spacing-3);
  max-height: 500px;
  overflow-y: auto;
}
</style>
