<template>
  <!-- Enhanced Analytics Dashboard Cards -->
  <div class="enhanced-analytics-grid">
      <!-- System Overview -->
      <BaseCard scrollable variant="dark" size="md">
        <template #header>
          <AnalyticsSectionHeader
            icon="tachometer-alt"
            :title="$t('analytics.codebase.overview.title')"
            :state="realTimeEnabled ? $t('analytics.codebase.overview.live') : $t('analytics.codebase.overview.static')"
            :loading="loading?.overview"
            :export-reason="systemOverview ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
            @refresh="emit('load-system-overview')"
            @export="(fmt) => emit('export', 'system-overview', fmt)"
          />
        </template>
        <SectionStatus v-if="(loading?.overview && !systemOverview) || errors?.overview" :loading="loading?.overview && !systemOverview" :error="errors?.overview" :has-content="!!systemOverview" @retry="emit('load-system-overview')" />
        <div v-if="systemOverview" class="metrics-grid">
          <div class="metric-item">
            <div class="metric-label">{{ $t('analytics.codebase.overview.apiRequestsTotal') }}</div>
            <div class="metric-value">{{ systemOverview.api_requests_total ?? $t('analytics.codebase.quality.notAvailable') }}</div>
          </div>
          <div class="metric-item">
            <div class="metric-label">{{ $t('analytics.codebase.overview.avgResponseTime') }}</div>
            <div class="metric-value"><template v-if="systemOverview.average_response_time !== null">{{ systemOverview.average_response_time }}ms</template><template v-else>{{ $t('analytics.codebase.quality.notAvailable') }}</template></div>
          </div>
          <div class="metric-item">
            <div class="metric-label">{{ $t('analytics.codebase.overview.activeConnections') }}</div>
            <div class="metric-value">{{ systemOverview.active_connections ?? $t('analytics.codebase.quality.notAvailable') }}</div>
          </div>
          <div class="metric-item">
            <div class="metric-label">{{ $t('analytics.codebase.overview.systemHealth') }}</div>
            <div class="metric-value" :class="getHealthClass(systemOverview.system_health)">
              {{ systemOverview.system_health ?? $t('analytics.codebase.quality.notAvailable') }}
            </div>
          </div>
        </div>
        <EmptyState
          v-else-if="!loading?.overview && !errors?.overview"
          icon="database"
          :message="$t('analytics.codebase.overview.noMetrics')"
        >
          <template #actions>
            <button @click="emit('load-system-overview')" class="btn-link">
              {{ $t('analytics.codebase.actions.loadMetrics') }}
            </button>
          </template>
        </EmptyState>
      </BaseCard>

      <!-- Communication Patterns -->
      <BaseCard scrollable variant="dark" size="md">
        <template #header>
          <AnalyticsSectionHeader
            icon="network-wired"
            :title="$t('analytics.codebase.communication.title')"
            :loading="loading?.communication"
            :export-reason="communicationPatterns ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
            @refresh="emit('load-communication-patterns')"
            @export="(fmt) => emit('export', 'communication-patterns', fmt)"
          />
        </template>
        <SectionStatus v-if="(loading?.communication && !communicationPatterns) || errors?.communication" :loading="loading?.communication && !communicationPatterns" :error="errors?.communication" :has-content="!!communicationPatterns" @retry="emit('load-communication-patterns')" />
        <div v-if="communicationPatterns" class="communication-metrics">
          <div class="pattern-item">
            <div class="pattern-label">{{ $t('analytics.codebase.overview.apiRequestsTotal') }}</div>
            <div class="pattern-value">{{ communicationPatterns.api_calls_total ?? $t('analytics.codebase.quality.notAvailable') }}</div>
          </div>
          <div class="pattern-item">
            <div class="pattern-label">{{ $t('analytics.codebase.overview.avgResponseTime') }}</div>
            <div class="pattern-value">{{ communicationPatterns.average_response_time === null ? $t('analytics.codebase.quality.notAvailable') : `${communicationPatterns.average_response_time} ms` }}</div>
          </div>
          <div class="pattern-item">
            <div class="pattern-label">{{ $t('analytics.codebase.communication.websocketEvents') }}</div>
            <div class="pattern-value">{{ communicationPatterns.websocket_events ?? $t('analytics.codebase.quality.notAvailable') }}</div>
          </div>
          <div class="pattern-item">
            <div class="pattern-label">{{ $t('analytics.codebase.communication.uniqueEndpoints') }}</div>
            <div class="pattern-value">{{ communicationPatterns.unique_endpoints ?? $t('analytics.codebase.quality.notAvailable') }}</div>
          </div>
        </div>
        <EmptyState
          v-else-if="!loading?.communication && !errors?.communication"
          icon="wifi"
          :message="$t('analytics.codebase.communication.noData')"
        />
      </BaseCard>

      <!-- Code Quality -->
      <BaseCard scrollable variant="dark" size="md">
        <template #header>
          <AnalyticsSectionHeader
            icon="code-branch"
            :title="$t('analytics.codebase.quality.title')"
            :loading="loading?.quality"
            :export-reason="codeQuality ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
            @refresh="emit('load-code-quality')"
            @export="(fmt) => emit('export', 'code-quality', fmt)"
          />
        </template>
        <SectionStatus v-if="(loading?.quality && !codeQuality) || errors?.quality" :loading="loading?.quality && !codeQuality" :error="errors?.quality" :has-content="!!codeQuality" @retry="emit('load-code-quality')" />
        <div v-if="codeQuality" class="quality-metrics">
          <div class="quality-score" :class="getQualityClass(codeQuality.overall_score)">
            <div class="score-value">{{ codeQuality.overall_score ?? $t('analytics.codebase.quality.notAvailable') }}</div>
            <div class="score-label">{{ $t('analytics.codebase.quality.overallScore') }}</div>
          </div>
          <div class="quality-details">
            <div class="quality-item">
              <span class="quality-label">{{ $t('analytics.codebase.quality.testability') }}:</span>
              <span class="quality-value">{{ codeQuality.testability ?? $t('analytics.codebase.quality.notAvailable') }}</span>
            </div>
            <div class="quality-item">
              <span class="quality-label">{{ $t('analytics.codebase.quality.codeDuplicates') }}:</span>
              <span class="quality-value">{{ codeQuality.code_duplicates ?? $t('analytics.codebase.quality.notAvailable') }}</span>
            </div>
            <div class="quality-item">
              <span class="quality-label">{{ $t('analytics.codebase.quality.technicalDebt') }}:</span>
              <span class="quality-value"><template v-if="codeQuality.technical_debt !== null">{{ codeQuality.technical_debt }}h</template><template v-else>{{ $t('analytics.codebase.quality.notAvailable') }}</template></span>
            </div>
          </div>
        </div>
        <EmptyState
          v-else-if="!loading?.quality && !errors?.quality"
          icon="star"
          :message="$t('analytics.codebase.quality.noMetrics')"
        />
      </BaseCard>

      <!-- Performance Metrics -->
      <BaseCard scrollable variant="dark" size="md">
        <template #header>
          <AnalyticsSectionHeader
            icon="bolt"
            :title="$t('analytics.codebase.performance.title')"
            :loading="loading?.performance"
            :export-reason="performanceMetrics ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
            @refresh="emit('load-performance-metrics')"
            @export="(fmt) => emit('export', 'performance-metrics', fmt)"
          />
        </template>
        <SectionStatus v-if="(loading?.performance && !performanceMetrics) || errors?.performance" :loading="loading?.performance && !performanceMetrics" :error="errors?.performance" :has-content="!!performanceMetrics" @retry="emit('load-performance-metrics')" />
        <div v-if="performanceMetrics" class="performance-metrics-content">
          <div class="performance-gauge" :class="getEfficiencyClass(performanceMetrics.efficiency_score)">
            <div class="gauge-value"><template v-if="performanceMetrics.efficiency_score !== undefined">{{ performanceMetrics.efficiency_score }}%</template><template v-else>{{ $t('analytics.codebase.quality.notAvailable') }}</template></div>
            <div class="gauge-label">{{ $t('analytics.codebase.performance.efficiency') }}</div>
          </div>
          <div class="performance-details">
            <div class="performance-item">
              <span class="performance-label">{{ $t('analytics.codebase.performance.memoryUsage') }}:</span>
              <span class="performance-value"><template v-if="performanceMetrics.memory_percent !== undefined">{{ performanceMetrics.memory_percent }}%</template><template v-else>{{ $t('analytics.codebase.quality.notAvailable') }}</template></span>
            </div>
            <div class="performance-item">
              <span class="performance-label">{{ $t('analytics.codebase.performance.cpuUsage') }}:</span>
              <span class="performance-value"><template v-if="performanceMetrics.cpu_usage !== undefined">{{ performanceMetrics.cpu_usage }}%</template><template v-else>{{ $t('analytics.codebase.quality.notAvailable') }}</template></span>
            </div>
            <div class="performance-item">
              <span class="performance-label">{{ $t('analytics.codebase.performance.uptime') }}:</span>
              <span class="performance-value"><template v-if="performanceMetrics.uptime_seconds !== undefined">{{ performanceMetrics.uptime_seconds }}s</template><template v-else>{{ $t('analytics.codebase.quality.notAvailable') }}</template></span>
            </div>
          </div>
        </div>
        <EmptyState
          v-else-if="!loading?.performance && !errors?.performance"
          icon="rocket"
          :message="$t('analytics.codebase.performance.noData')"
        />
      </BaseCard>
  </div>
</template>

<script setup lang="ts">
import { BaseCard } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import EmptyState from '@/components/ui/EmptyState.vue'
import AnalyticsSectionHeader from '@/components/analytics/AnalyticsSectionHeader.vue'
import SectionStatus from '@/components/analytics/SectionStatus.vue'
import { createLogger } from '@/utils/debugUtils'
import type {
  CommunicationPatternsData,
  PerformanceMetricsData,
  SystemOverviewData,
} from '@/composables/analytics/useDashboardLoaders'

const logger = createLogger('CodebaseOverviewPanel')

useI18n()

type OverviewCard = 'overview' | 'communication' | 'quality' | 'performance'

interface CodeQualityData {
  overall_score: number | null
  testability: number | null
  code_duplicates: number | null
  technical_debt: number | null
}

interface Props {
  systemOverview: SystemOverviewData | null
  communicationPatterns: CommunicationPatternsData | null
  codeQuality: CodeQualityData | null
  performanceMetrics: PerformanceMetricsData | null
  realTimeEnabled?: boolean
  loading?: Partial<Record<OverviewCard, boolean>>
  errors?: Partial<Record<OverviewCard, string>>
}

defineProps<Props>()

const emit = defineEmits<{
  'load-system-overview': []
  'load-communication-patterns': []
  'load-code-quality': []
  'load-performance-metrics': []
  export: [section: 'system-overview' | 'communication-patterns' | 'code-quality' | 'performance-metrics', format: 'md' | 'json']
}>()

const getHealthClass = (health: string | null): string => {
  logger.debug('getHealthClass called', { health })
  switch (health?.toLowerCase()) {
    case 'healthy':
      return 'health-good'
    case 'warning':
      return 'health-warning'
    case 'critical':
      return 'health-critical'
    default:
      return 'health-unknown'
  }
}

const getEfficiencyClass = (score: number | undefined): string => {
  if (score === undefined) return ''
  if (score >= 80) return 'efficiency-high'
  if (score >= 60) return 'efficiency-medium'
  return 'efficiency-low'
}

const getQualityClass = (score: number | null): string => {
  if (score === null) return '' // not available: the element keeps its base styling
  if (score >= 80) return 'quality-high'
  if (score >= 60) return 'quality-medium'
  return 'quality-low'
}
</script>

<style scoped src="@/components/analytics/styles/section-header.css"></style>

<style scoped>
.enhanced-analytics-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: var(--spacing-5);
  margin-bottom: var(--spacing-8);
}

.metrics-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: var(--spacing-4);
}

.metric-item {
  text-align: center;
}

.metric-label {
  font-size: 0.8em;
  color: var(--text-muted);
  margin-bottom: var(--spacing-1);
}

.metric-value {
  font-size: 1.4em;
  font-weight: 700;
  color: var(--text-primary);
}

.metric-value.health-good { color: var(--ok-fg); }
.metric-value.health-warning { color: var(--warn-fg); }
.metric-value.health-critical { color: var(--alert-text); }
.metric-value.health-unknown { color: var(--text-tertiary); }

.communication-metrics,
.performance-details,
.quality-details {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-3);
}

.pattern-item,
.performance-item,
.quality-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--spacing-2) var(--spacing-0);
  border-bottom: 1px solid var(--bg-tertiary);
}

.pattern-item:last-child,
.performance-item:last-child,
.quality-item:last-child {
  border-bottom: none;
}

.pattern-label,
.performance-label,
.quality-label {
  color: var(--text-secondary);
  font-size: 0.9em;
}

.pattern-value,
.performance-value,
.quality-value {
  color: var(--text-primary);
  font-weight: 600;
}

.quality-score,
.performance-gauge {
  text-align: center;
  margin-bottom: var(--spacing-4);
  padding: var(--spacing-4);
  border-radius: var(--radius-lg);
}

.score-value,
.gauge-value {
  font-size: 2.5em;
  font-weight: 700;
  margin-bottom: var(--spacing-1);
}

.score-label,
.gauge-label {
  font-size: 0.9em;
  color: inherit;
}

.quality-high,
.efficiency-high {
  background: var(--ok-bg);
  color: var(--ok-fg);
}

.quality-medium,
.efficiency-medium {
  background: var(--warn-bg);
  color: var(--warn-fg);
}

.quality-low,
.efficiency-low {
  background: var(--bad-bg);
  color: var(--bad-fg);
}

.btn-link {
  background: none;
  border: none;
  color: var(--text-link);
  cursor: pointer;
  text-decoration: underline;
  font-size: 0.9em;
}

.btn-link:hover {
  color: var(--text-link-hover);
}

.performance-metrics-content {
  display: flex;
  flex-direction: column;
}

@media (max-width: 768px) {
  .enhanced-analytics-grid {
    grid-template-columns: 1fr;
  }

  .metrics-grid {
    grid-template-columns: 1fr;
  }
}
</style>
