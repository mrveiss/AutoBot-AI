<template>
  <div v-if="systemOverview || communicationPatterns || codeQuality || performanceMetrics" class="overview-export">
    <SectionExportButtons @export="(fmt) => emit('export', fmt)" />
  </div>
  <!-- Enhanced Analytics Dashboard Cards -->
  <div class="enhanced-analytics-grid">
      <!-- System Overview -->
      <BaseCard scrollable variant="dark" size="md">
        <template #header>
          <div class="card-header-content">
            <h3><Icon name="tachometer-alt" /> {{ $t('analytics.codebase.overview.title') }}</h3>
            <div class="refresh-indicator" :class="{ active: realTimeEnabled }">
              <Icon name="circle" />
              {{ realTimeEnabled ? $t('analytics.codebase.overview.live') : $t('analytics.codebase.overview.static') }}
            </div>
          </div>
        </template>
        <div v-if="systemOverview" class="metrics-grid">
          <div class="metric-item">
            <div class="metric-label">{{ $t('analytics.codebase.overview.apiRequestsPerMin') }}</div>
            <div class="metric-value">{{ systemOverview.api_requests_per_minute || 0 }}</div>
          </div>
          <div class="metric-item">
            <div class="metric-label">{{ $t('analytics.codebase.overview.avgResponseTime') }}</div>
            <div class="metric-value">{{ systemOverview.average_response_time || 0 }}ms</div>
          </div>
          <div class="metric-item">
            <div class="metric-label">{{ $t('analytics.codebase.overview.activeConnections') }}</div>
            <div class="metric-value">{{ systemOverview.active_connections || 0 }}</div>
          </div>
          <div class="metric-item">
            <div class="metric-label">{{ $t('analytics.codebase.overview.systemHealth') }}</div>
            <div class="metric-value" :class="getHealthClass(systemOverview.system_health)">
              {{ systemOverview.system_health || $t('analytics.codebase.shared.unknown') }}
            </div>
          </div>
        </div>
        <EmptyState
          v-else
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
          <div class="card-header-content">
            <h3><Icon name="network-wired" /> {{ $t('analytics.codebase.communication.title') }}</h3>
            <button @click="emit('load-communication-patterns')" class="refresh-btn">
              <Icon name="sync" />
            </button>
          </div>
        </template>
        <div v-if="communicationPatterns" class="communication-metrics">
          <div class="pattern-item">
            <div class="pattern-label">{{ $t('analytics.codebase.communication.websocketConnections') }}</div>
            <div class="pattern-value">{{ communicationPatterns.websocket_connections || 0 }}</div>
          </div>
          <div class="pattern-item">
            <div class="pattern-label">{{ $t('analytics.codebase.communication.apiCallFrequency') }}</div>
            <div class="pattern-value">{{ communicationPatterns.api_call_frequency || 0 }}/min</div>
          </div>
          <div class="pattern-item">
            <div class="pattern-label">{{ $t('analytics.codebase.communication.dataTransferRate') }}</div>
            <div class="pattern-value">{{ communicationPatterns.data_transfer_rate || 0 }} KB/s</div>
          </div>
          <div class="pattern-item">
            <div class="pattern-label">{{ $t('analytics.codebase.communication.uniqueEndpoints') }}</div>
            <div class="pattern-value">{{ communicationPatterns.unique_endpoints || 0 }}</div>
          </div>
        </div>
        <EmptyState
          v-else
          icon="wifi"
          :message="$t('analytics.codebase.communication.noData')"
        />
      </BaseCard>

      <!-- Code Quality -->
      <BaseCard scrollable variant="dark" size="md">
        <template #header>
          <div class="card-header-content">
            <h3><Icon name="code-branch" /> {{ $t('analytics.codebase.quality.title') }}</h3>
            <button @click="emit('load-code-quality')" class="refresh-btn">
              <Icon name="sync" />
            </button>
          </div>
        </template>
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
          v-else
          icon="star"
          :message="$t('analytics.codebase.quality.noMetrics')"
        />
      </BaseCard>

      <!-- Performance Metrics -->
      <BaseCard scrollable variant="dark" size="md">
        <template #header>
          <div class="card-header-content">
            <h3><Icon name="bolt" /> {{ $t('analytics.codebase.performance.title') }}</h3>
            <button @click="emit('load-performance-metrics')" class="refresh-btn">
              <Icon name="sync" />
            </button>
          </div>
        </template>
        <div v-if="performanceMetrics" class="performance-metrics-content">
          <div class="performance-gauge" :class="getEfficiencyClass(performanceMetrics.efficiency_score)">
            <div class="gauge-value">{{ performanceMetrics.efficiency_score || 0 }}%</div>
            <div class="gauge-label">{{ $t('analytics.codebase.performance.efficiency') }}</div>
          </div>
          <div class="performance-details">
            <div class="performance-item">
              <span class="performance-label">{{ $t('analytics.codebase.performance.memoryUsage') }}:</span>
              <span class="performance-value">{{ performanceMetrics.memory_usage || 0 }}MB</span>
            </div>
            <div class="performance-item">
              <span class="performance-label">{{ $t('analytics.codebase.performance.cpuUsage') }}:</span>
              <span class="performance-value">{{ performanceMetrics.cpu_usage || 0 }}%</span>
            </div>
            <div class="performance-item">
              <span class="performance-label">{{ $t('analytics.codebase.performance.loadTime') }}:</span>
              <span class="performance-value">{{ performanceMetrics.load_time || 0 }}ms</span>
            </div>
          </div>
        </div>
        <EmptyState
          v-else
          icon="rocket"
          :message="$t('analytics.codebase.performance.noData')"
        />
      </BaseCard>
  </div>
</template>

<script setup lang="ts">
import { BaseCard } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import SectionExportButtons from '@/components/analytics/SectionExportButtons.vue'
import { useI18n } from 'vue-i18n'
import EmptyState from '@/components/ui/EmptyState.vue'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('CodebaseOverviewPanel')

useI18n()

interface SystemOverviewData {
  api_requests_per_minute: number
  average_response_time: number
  active_connections: number
  system_health: string
}

interface CommunicationPatternsData {
  websocket_connections: number
  api_call_frequency: number
  data_transfer_rate: number
  unique_endpoints: number
}

interface CodeQualityData {
  overall_score: number | null
  testability: number | null
  code_duplicates: number | null
  technical_debt: number | null
}

interface PerformanceMetricsData {
  efficiency_score: number
  memory_usage: number
  cpu_usage: number
  load_time: number
}

interface Props {
  systemOverview: SystemOverviewData | null
  communicationPatterns: CommunicationPatternsData | null
  codeQuality: CodeQualityData | null
  performanceMetrics: PerformanceMetricsData | null
  realTimeEnabled?: boolean
}

defineProps<Props>()

const emit = defineEmits<{
  'load-system-overview': []
  'load-communication-patterns': []
  'load-code-quality': []
  'load-performance-metrics': []
  export: [format: 'md' | 'json']
}>()

const getHealthClass = (health: string | undefined): string => {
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

const getEfficiencyClass = (score: number): string => {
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

<style scoped>
.overview-export {
  display: flex;
  justify-content: flex-end;
}

.enhanced-analytics-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: var(--spacing-5);
  margin-bottom: var(--spacing-8);
}

.card-header-content {
  display: flex;
  justify-content: space-between;
  align-items: center;
  width: 100%;
}

.card-header-content h3 {
  margin: var(--spacing-0);
  color: var(--text-primary);
  font-size: 1.1em;
  font-weight: 600;
}

.refresh-indicator {
  display: flex;
  align-items: center;
  gap: var(--spacing-1-5);
  font-size: 0.8em;
  color: var(--text-muted);
}

.refresh-indicator.active {
  color: var(--ok-fg);
}

.refresh-indicator .fas {
  font-size: 0.7em;
}

.refresh-btn {
  background: var(--bg-card);
  border: 1px solid var(--border-default);
  color: var(--text-primary);
  padding: var(--spacing-1-5) var(--spacing-2);
  border-radius: var(--radius-md);
  cursor: pointer;
  transition: all var(--duration-200);
}

.refresh-btn:hover {
  background: var(--bg-tertiary);
  color: var(--text-primary);
}

/* Issue #609: Section Export Buttons */
.section-export-buttons {
  display: inline-flex;
  gap: var(--spacing-1);
  margin-left: var(--spacing-2-5);
}

.export-btn {
  background: var(--bg-card);
  border: 1px solid var(--border-default);
  color: var(--text-primary);
  padding: var(--spacing-1) var(--spacing-2);
  border-radius: var(--radius-default);
  font-size: var(--text-xs);
  cursor: pointer;
  transition: all var(--duration-200);
  display: inline-flex;
  align-items: center;
  gap: var(--spacing-1);
}

.export-btn:hover {
  background: var(--bg-tertiary);
  color: var(--text-primary);
  border-color: var(--border-default);
}

.export-btn .icon {
  width: 0.7rem;
  height: 0.7rem;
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

/* Traditional Analytics Section */
.analytics-section {
  background: var(--bg-card);
  border-radius: var(--radius-xl);
  padding: var(--spacing-6);
  border: 1px solid var(--border-default);
}

.real-time-controls {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--spacing-6);
  padding-bottom: var(--spacing-4);
  border-bottom: 1px solid var(--bg-tertiary);
}

.toggle-switch {
  display: flex;
  align-items: center;
  gap: var(--spacing-2-5);
  cursor: pointer;
  color: var(--text-secondary);
}

.toggle-switch input {
  display: none;
}

.toggle-slider {
  width: 40px;
  height: 20px;
  background: var(--bg-tertiary);
  border-radius: var(--radius-xl);
  position: relative;
  transition: all var(--duration-300);
}

.toggle-slider:before {
  content: '';
  width: 16px;
  height: 16px;
  background: var(--text-on-primary);
  border-radius: 50%;
  position: absolute;
  top: 2px;
  left: 2px;
  transition: all var(--duration-300);
}

.toggle-switch input:checked + .toggle-slider {
  background: var(--chart-green);
}

.toggle-switch input:checked + .toggle-slider:before {
  transform: translateX(20px);
}

.refresh-all-btn {
  background: var(--color-primary);
  color: var(--text-on-primary);
  border: none;
  padding: var(--spacing-2) var(--spacing-4);
  border-radius: var(--radius-md);
  cursor: pointer;
  transition: all var(--duration-200);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.refresh-all-btn:hover {
  background: var(--color-primary-hover);
}

.stats-section {
  margin-bottom: var(--spacing-8);
}

.stats-section h3 {
  color: var(--text-primary);
  margin-bottom: var(--spacing-4);
  font-size: 1.2em;
  font-weight: 600;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: var(--spacing-4);
}

.stat-value {
  font-size: 2em;
  font-weight: 700;
  color: var(--text-primary);
  margin-bottom: var(--spacing-1);
  text-align: center;
}

.stat-label {
  color: var(--text-muted);
  font-size: 0.9em;
  text-align: center;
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

  .real-time-controls {
    flex-direction: column;
    gap: var(--spacing-3);
    align-items: stretch;
  }

  .stats-grid {
    grid-template-columns: repeat(2, 1fr);
  }
}

@media (max-width: 480px) {
  .stats-grid {
    grid-template-columns: 1fr;
  }
}
</style>
