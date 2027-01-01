<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->

<!-- Issue #1469: Extracted from CodebaseAnalytics.vue — API Endpoint Coverage section (#527) -->
<template>
  <div class="api-endpoints-section analytics-section">
    <h3>
      <Icon name="plug" /> {{ $t('analytics.codebase.apiCoverage.title') }}
      <span v-if="analysis" class="total-count">
        ({{ $t('analytics.codebase.shared.coveragePercent', { percent: analysis.coverage_percentage?.toFixed(1) || 0 }) }})
      </span>
      <button
        @click="emit('refresh')"
        :disabled="loading"
        class="refresh-btn"
        style="margin-left: 10px;"
      >
        <i :class="loading ? 'fas fa-spinner fa-spin' : 'fas fa-sync-alt'"></i>
      </button>
      <div class="section-export-buttons">
        <button
          @click="emit('export', 'md')"
          class="export-btn"
          :title="$t('analytics.codebase.actions.exportMarkdown')"
          :disabled="!analysis"
        >
          <Icon name="file-alt" /> MD
        </button>
        <button
          @click="emit('export', 'json')"
          class="export-btn"
          :title="$t('analytics.codebase.actions.exportJson')"
          :disabled="!analysis"
        >
          <Icon name="file-code" /> JSON
        </button>
      </div>
    </h3>

    <div v-if="loading" class="loading-state">
      <Icon name="spinner" :spin="true" /> {{ $t('analytics.codebase.apiCoverage.scanning') }}
    </div>

    <div v-else-if="error" class="error-state">
      <Icon name="exclamation-triangle" /> {{ error }}
      <button @click="emit('refresh')" class="btn-link">
        {{ $t('analytics.codebase.actions.retry') }}
      </button>
    </div>

    <div v-else-if="analysis">
      <div class="summary-cards">
        <div class="summary-card total">
          <div class="summary-value">{{ analysis.backend_endpoints || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.codebase.apiCoverage.backendEndpoints') }}</div>
        </div>
        <div class="summary-card info">
          <div class="summary-value">{{ analysis.frontend_calls || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.codebase.apiCoverage.frontendCalls') }}</div>
        </div>
        <div class="summary-card success">
          <div class="summary-value">{{ analysis.used_endpoints || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.codebase.apiCoverage.usedEndpoints') }}</div>
        </div>
        <div class="summary-card warning">
          <div class="summary-value">{{ analysis.orphaned_endpoints || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.codebase.apiCoverage.orphaned') }}</div>
        </div>
        <div class="summary-card critical">
          <div class="summary-value">{{ analysis.missing_endpoints || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.codebase.apiCoverage.missing') }}</div>
        </div>
      </div>

      <div class="coverage-bar-container">
        <div class="coverage-label">
          <span>{{ $t('analytics.codebase.apiCoverage.coverageLabel') }}</span>
          <span
            class="coverage-value"
            :class="getCoverageClass(analysis.coverage_percentage)"
          >
            {{ analysis.coverage_percentage?.toFixed(1) || 0 }}%
          </span>
        </div>
        <div class="coverage-bar">
          <div
            class="coverage-fill"
            :style="{ width: (analysis.coverage_percentage || 0) + '%' }"
            :class="getCoverageClass(analysis.coverage_percentage)"
          ></div>
        </div>
      </div>

      <div class="accordion-groups">
        <!-- Orphaned Endpoints -->
        <div v-if="analysis.orphaned?.length > 0" class="accordion-group">
          <div
            class="accordion-header warning"
            @click="toggle('orphaned')"
          >
            <div class="header-info">
              <i :class="isExpanded('orphaned') ? 'fas fa-chevron-down' : 'fas fa-chevron-right'"></i>
              <span class="header-name">
                {{ $t('analytics.codebase.apiCoverage.orphanedEndpoints') }}
              </span>
              <span class="header-count">({{ analysis.orphaned.length }})</span>
            </div>
            <div class="header-badges">
              <span class="severity-badge warning">
                {{ $t('analytics.codebase.apiCoverage.unusedCode') }}
              </span>
            </div>
          </div>
          <transition name="accordion">
            <div v-if="isExpanded('orphaned')" class="accordion-items">
              <div
                v-for="(ep, index) in visible('orphaned', analysis.orphaned)"
                :key="'orphan-' + index"
                class="list-item item-warning"
              >
                <div class="item-header">
                  <span class="method-badge" :class="ep.method?.toLowerCase()">{{ ep.method }}</span>
                  <span class="item-path">{{ ep.path }}</span>
                </div>
                <div class="item-location">📁 {{ ep.file_path }}:{{ ep.line_number }}</div>
              </div>
              <TruncationNotice :shown="shown('orphaned', analysis.orphaned.length)" :total="analysis.orphaned.length" :step="30" @show-more="showMore('orphaned')" />
            </div>
          </transition>
        </div>

        <!-- Missing Endpoints -->
        <div v-if="analysis.missing?.length > 0" class="accordion-group">
          <div
            class="accordion-header critical"
            @click="toggle('missing')"
          >
            <div class="header-info">
              <i :class="isExpanded('missing') ? 'fas fa-chevron-down' : 'fas fa-chevron-right'"></i>
              <span class="header-name">
                {{ $t('analytics.codebase.apiCoverage.missingEndpoints') }}
              </span>
              <span class="header-count">({{ analysis.missing.length }})</span>
            </div>
            <div class="header-badges">
              <span class="severity-badge critical">
                {{ $t('analytics.codebase.apiCoverage.potentialBugs') }}
              </span>
            </div>
          </div>
          <transition name="accordion">
            <div v-if="isExpanded('missing')" class="accordion-items">
              <div
                v-for="(ep, index) in visible('missing', analysis.missing)"
                :key="'missing-' + index"
                class="list-item item-critical"
              >
                <div class="item-header">
                  <span class="method-badge" :class="ep.method?.toLowerCase()">{{ ep.method }}</span>
                  <span class="item-path">{{ ep.path }}</span>
                </div>
                <div class="item-location">📁 {{ ep.file_path }}:{{ ep.line_number }}</div>
                <div v-if="ep.details" class="item-details">{{ ep.details }}</div>
              </div>
              <TruncationNotice :shown="shown('missing', analysis.missing.length)" :total="analysis.missing.length" :step="30" @show-more="showMore('missing')" />
            </div>
          </transition>
        </div>

        <!-- Used Endpoints -->
        <div v-if="(analysis.used?.length ?? 0) > 0" class="accordion-group">
          <div
            class="accordion-header success"
            @click="toggle('used')"
          >
            <div class="header-info">
              <i :class="isExpanded('used') ? 'fas fa-chevron-down' : 'fas fa-chevron-right'"></i>
              <span class="header-name">
                {{ $t('analytics.codebase.apiCoverage.usedEndpointsHeader') }}
              </span>
              <span class="header-count">({{ analysis.used?.length ?? 0 }})</span>
            </div>
            <div class="header-badges">
              <span class="severity-badge success">
                {{ $t('analytics.codebase.apiCoverage.active') }}
              </span>
            </div>
          </div>
          <transition name="accordion">
            <div v-if="isExpanded('used')" class="accordion-items">
              <div
                v-for="(usage, index) in visible('used', analysis.used)"
                :key="'used-' + index"
                class="list-item item-success"
              >
                <div class="item-header">
                  <span
                    class="method-badge"
                    :class="usage.endpoint?.method?.toLowerCase()"
                  >{{ usage.endpoint?.method }}</span>
                  <span class="item-path">{{ usage.endpoint?.path }}</span>
                  <span class="call-count-badge">{{ $t('analytics.codebase.shared.calls', { count: usage.call_count }, usage.call_count ?? 0) }}</span>
                </div>
                <div class="item-location">
                  📁 {{ usage.endpoint?.file_path }}:{{ usage.endpoint?.line_number }}
                </div>
              </div>
              <TruncationNotice :shown="shown('used', (analysis.used?.length ?? 0))" :total="(analysis.used?.length ?? 0)" :step="30" @show-more="showMore('used')" />
            </div>
          </transition>
        </div>
      </div>

      <div v-if="analysis.scan_timestamp" class="scan-timestamp">
        <Icon name="clock" /> {{ $t('analytics.codebase.actions.lastScan') }}:
        {{ formatTimestamp(analysis.scan_timestamp) }}
      </div>
    </div>

    <IconEmptyState
      v-else
      icon="plug"
      :message="$t('analytics.codebase.apiCoverage.noData')"
    />
  </div>
</template>

<script setup lang="ts">
import IconEmptyState from '@/components/ui/IconEmptyState.vue'
import { useShowMore } from '@autobot/ui'
import TruncationNotice from '../TruncationNotice.vue'
import { useExpansion } from '@/composables/useExpansion'
import Icon from '@/components/ui/Icon.vue'
import { createDateFormatter } from '@/utils/formatHelpers'

interface ApiEndpointInfo {
  path: string
  method?: string
  function_name?: string
  file_path?: string
  line_number?: number
  details?: string
  [key: string]: unknown
}

interface ApiUsageInfo {
  endpoint?: ApiEndpointInfo
  call_count?: number
  [key: string]: unknown
}

interface ApiEndpointAnalysisResult {
  coverage_percentage: number
  backend_endpoints: number
  frontend_calls: number
  used_endpoints: number
  orphaned_endpoints: number
  missing_endpoints: number
  orphaned: ApiEndpointInfo[]
  missing: ApiEndpointInfo[]
  used?: ApiUsageInfo[]
  scan_timestamp?: string | number | Date
  [key: string]: unknown
}

const props = defineProps<{
  analysis: ApiEndpointAnalysisResult | null
  loading: boolean
  error: string | null
}>()

// #12741: a capped list is expandable; the notice below it is the control.
const PAGE_SIZE = 30
const { visible, shown, showMore } = useShowMore(PAGE_SIZE, () => props.analysis)

const emit = defineEmits<{
  refresh: []
  export: [format: 'md' | 'json']
}>()

type Section = 'orphaned' | 'missing' | 'used'
const { isExpanded, toggle } = useExpansion<Section>()

function getCoverageClass(percentage: number): string {
  if (!percentage || percentage < 50) return 'critical'
  if (percentage < 75) return 'warning'
  if (percentage < 90) return 'info'
  return 'success'
}

const formatTimestamp = createDateFormatter({ emptyText: 'Unknown' })
</script>

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>

<style scoped>
/* Charts Section Styles */

.api-endpoints-section {
  margin-top: var(--spacing-8);
  padding: var(--spacing-6);
  background: var(--bg-card);
  border-radius: var(--radius-xl);
  border: 1px solid var(--border-default);
  contain: layout style;}

.api-endpoints-section h3 {
  display: flex;
  align-items: center;
  gap: var(--spacing-2-5);
  margin: var(--spacing-0) var(--spacing-0) var(--spacing-5) var(--spacing-0);
  color: var(--text-secondary);
  font-size: 1.1rem;
  font-weight: 600;
}

.api-endpoints-section h3 i {
  color: var(--chart-blue);
}

/* Coverage Bar */
.coverage-bar-container {
  margin: var(--spacing-5) var(--spacing-0);
  padding: var(--spacing-4);
  background: var(--bg-tertiary);
  border-radius: var(--radius-lg);
}

.coverage-label {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--spacing-2);
  color: var(--text-muted);
  font-size: 0.9rem;
}

.coverage-value {
  font-weight: 600;
  font-size: var(--text-base);
}

.coverage-value.success { color: var(--ok-fg); }

.coverage-value.info { color: var(--info-fg); }

.coverage-value.warning { color: var(--warn-fg); }

.coverage-value.critical { color: var(--alert-text); }

.coverage-bar {
  height: 12px;
  background: var(--bar-track);
  border-radius: var(--radius-md);
  overflow: hidden;
}

.coverage-fill {
  height: 100%;
  border-radius: var(--radius-md);
  transition: width var(--duration-300) var(--ease-out);
}

.coverage-fill.success { background: var(--color-success); }

.coverage-fill.info { background: var(--color-primary); }

.coverage-fill.warning { background: var(--color-warning); }

.coverage-fill.critical { background: var(--color-error); }
</style>
