<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->

<!-- Issue #1469: Extracted from CodebaseAnalytics.vue — Code Intelligence Analysis section -->
<template>
  <div class="code-intelligence-section analytics-section">
    <AnalyticsSectionHeader
      icon="brain" :result-of="['security_findings', 'performance_findings', 'redis_findings']"
      :title="$t('analytics.codebase.intelligence.title')"
      :count="totalFindings > 0 ? `(${totalFindings.toLocaleString()} ${$t('analytics.codebase.sectionHeader.findings')})` : ''"
      :loading="rereading" :refresh-reason="scanReason" @refresh="emit('reread')"
      :export-reason="hasFindings || exportable ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
      @export="(fmt) => emit('export', fmt)"
    >
      <template #actions>
        <SectionButton
          icon="file-code"
          :loading="fileScanning"
          :label="$t('analytics.codebase.intelligence.scanFile')"
          :title="$t('analytics.codebase.intelligence.scanFileTitle')"
          @click="showFileScanModal = true"
        />
        <SectionButton
          variant="primary"
          icon="search"
          :label="analysisLoading ? $t('analytics.codebase.buttons.analyzing') : $t('analytics.codebase.intelligence.analyze')"
          :title="$t('analytics.codebase.intelligence.runAnalysisTitle')"
          :loading="analysisLoading"
          :reason="scanReason"
          @click="emit('run-analysis')"
        />
      </template>
    </AnalyticsSectionHeader>

    <SectionStatus v-if="analysisLoading || error" :loading="analysisLoading" :error="error" :has-content="hasFindings" @retry="emit('retry')" />
    <p v-for="(file, list) in fileScopes" :key="list" class="file-scope" role="status">
      {{ $t('analytics.codebase.intelligence.fileScope', { list: $t(LIST_LABELS[list]), file }) }}
    </p>

    <!-- Code Intelligence Tabs -->
    <div v-if="hasFindings" class="code-intel-tabs">
      <div class="tabs-header">
        <button
          v-for="tab in tabs"
          :key="tab.id"
          @click="activeTab = tab.id"
          :class="['tab-btn', { active: activeTab === tab.id }]"
        >
          <Icon :name="tab.icon" />
          {{ $t(tab.labelKey) }}
          <span v-if="getTabCount(tab.id) > 0" class="tab-count">
            {{ getTabCount(tab.id) }}
          </span>
        </button>
      </div>

      <div class="tabs-content">
        <SecurityFindingsPanel
          v-if="activeTab === 'security'"
          :findings="props.securityFindings"
          :loading="props.findingsLoading && !hasFindings"
        />
        <PerformanceFindingsPanel
          v-if="activeTab === 'performance'"
          :findings="props.performanceFindings"
          :loading="props.findingsLoading && !hasFindings"
        />
        <RedisFindingsPanel
          v-if="activeTab === 'redis'"
          :findings="props.redisFindings"
          :loading="props.findingsLoading && !hasFindings"
        />
      </div>
    </div>

    <EmptyState
      v-else-if="!analysisLoading && !error"
      icon="brain"
      :message="$t('analytics.codebase.intelligence.noData')"
    >
      <template #actions>
        <button @click="emit('run-analysis')" class="btn-link" :disabled="!!scanReason" :title="scanReason || undefined">
          {{ $t('analytics.codebase.intelligence.runAnalysis') }}
        </button>
      </template>
    </EmptyState>

    <!-- File Scan Modal -->
    <FileScanModal
      :show="showFileScanModal"
      @close="showFileScanModal = false"
      @scan="(path, types) => emit('scan-file', path, types)"
    />
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import { ref, computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type {
  SecurityFinding,
  PerformanceFinding,
  RedisOptimizationFinding,
} from '@/types/codeIntelligence'
import EmptyState from '@/components/ui/EmptyState.vue'
import SecurityFindingsPanel from '@/components/analytics/code-intelligence/SecurityFindingsPanel.vue'
import PerformanceFindingsPanel from '@/components/analytics/code-intelligence/PerformanceFindingsPanel.vue'
import RedisFindingsPanel from '@/components/analytics/code-intelligence/RedisFindingsPanel.vue'
import FileScanModal from '@/components/analytics/code-intelligence/FileScanModal.vue'
import AnalyticsSectionHeader from '@/components/analytics/AnalyticsSectionHeader.vue'
import SectionButton from '@/components/analytics/SectionButton.vue'
import SectionStatus from '@/components/analytics/SectionStatus.vue'
import { FINDINGS_LIST_LABELS as LIST_LABELS, type FindingsList } from '@/composables/analytics/resultExports'

// eslint-disable-next-line @typescript-eslint/no-unused-vars
const { t } = useI18n()

interface Props {
  securityFindings: SecurityFinding[]
  performanceFindings: PerformanceFinding[]
  redisFindings: RedisOptimizationFinding[]
  findingsLoading: boolean
  analysisLoading: boolean
  totalFindings: number
  /** A run has answered or failed, so there is something to export even with no finding. */
  exportable?: boolean
  /** The last run failed: not the same as "not run yet". */
  error?: string
  fileScanning?: boolean
  /** The stored findings are being read again. */
  rereading?: boolean
  /** Why a run over the source cannot start (no source); empty when it can. */
  scanReason?: string
  /** The lists that hold one scanned file's findings, and that file. */
  fileScopes?: Partial<Record<FindingsList, string>>
}

const props = defineProps<Props>()

const emit = defineEmits<{
  'run-analysis': []
  retry: []
  reread: []
  export: [format: 'md' | 'json']
  'scan-file': [filePath: string, scanTypes: { security: boolean; performance: boolean; redis: boolean }]
}>()

// UI-only state — kept local to this component
const activeTab = ref<'security' | 'performance' | 'redis'>('security')
const showFileScanModal = ref(false)

const tabs = [
  {
    id: 'security' as const,
    labelKey: 'analytics.codebase.intelligence.security',
    icon: 'shield-alt' as const,
  },
  {
    id: 'performance' as const,
    labelKey: 'analytics.codebase.intelligence.performanceLabel',
    icon: 'tachometer-alt' as const,
  },
  {
    id: 'redis' as const,
    labelKey: 'analytics.codebase.intelligence.redisLabel',
    icon: 'database' as const,
  },
]

const hasFindings = computed(() => props.totalFindings > 0)

const getTabCount = (tabId: string): number => {
  switch (tabId) {
    case 'security':
      return props.securityFindings.length
    case 'performance':
      return props.performanceFindings.length
    case 'redis':
      return props.redisFindings.length
    default:
      return 0
  }
}
</script>

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>
<style scoped src="@/components/analytics/styles/file-scope.css"></style>
<style scoped>
/* A link of its own, not part of a message: the mockup's link colour (#24015) */
.code-intelligence-section .btn-link {
  color: var(--text-link);
}

.code-intelligence-section .btn-link:hover {
  color: var(--text-link-hover);
}

/* Code Intelligence Tabs */
.code-intel-tabs {
  margin-top: var(--spacing-4);
}

.code-intel-tabs .tabs-header {
  display: flex;
  gap: var(--spacing-1);
  border-bottom: 1px solid var(--border-primary);
  margin-bottom: var(--spacing-4);
}

.code-intel-tabs .tab-btn {
  padding: var(--spacing-2) var(--spacing-4);
  background: transparent;
  border: none;
  border-bottom: 2px solid transparent;
  color: var(--text-secondary);
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  font-size: 0.9em;
  transition: all var(--duration-150) var(--ease-out);
}

.code-intel-tabs .tab-btn:hover {
  color: var(--text-primary);
}

.code-intel-tabs .tab-btn.active {
  color: var(--text-primary);
  border-bottom-color: var(--info-fg);
}

.code-intel-tabs .tab-count {
  background: var(--bg-tertiary);
  padding: var(--spacing-0-5) var(--spacing-2);
  border-radius: var(--radius-full);
  font-size: 0.8em;
}

.code-intel-tabs .tab-btn.active .tab-count {
  background: var(--info-bg);
  color: var(--info-fg);
}

.code-intel-tabs .tabs-content {
  min-height: 200px;
}
</style>
