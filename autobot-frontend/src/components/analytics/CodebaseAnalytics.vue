<template>
  <div class="codebase-analytics">
    <!-- Issue #1579: Header controls extracted to AnalyticsHeaderControls -->
    <AnalyticsHeaderControls
      :analyzing="analyzing"
      :root-path="rootPath"
      :selected-source="selectedSource"
      :scan-runner-running="scanRunner.running.value"
      :stop-disabled="analyzing && !currentJobId && !scanRunner.running.value"
      :loading-api-endpoints="loadingApiEndpoints"
      :analyzing-code-smells="analyzingCodeSmells"
      :exporting-report="exportingReport"
      :clearing-cache="clearingCache"
      @index-codebase="indexCodebase"
      @run-full-analysis="runFullAnalysis"
      @stop="handleStop"
      @test-declarations="getDeclarationsData"
      @test-duplicates="getDuplicatesData"
      @test-hardcodes="getHardcodesData"
      @test-npu="testNpuConnection"
      @test-data-state="testDataState"
      @reset-state="resetState"
      @test-all-endpoints="testAllEndpoints"
      @api-coverage="getApiEndpointCoverage"
      @code-smells="runCodeSmellAnalysis"
      @health-score="getCodeHealthScore"
      @export-report="exportReport()"
      @clear-cache="clearCache"
    />

    <!-- Project Header Card (#1713) -->
    <CodebaseProjectHeader v-if="selectedSource" :source="selectedSource" :project-label="selectedSourceProject" />

    <!-- Issue #1579: Progress indicators extracted to AnalyticsProgressSection -->
    <AnalyticsProgressSection
      :analyzing="analyzing"
      :analyzing-code-smells="analyzingCodeSmells"
      :progress-status="progressStatus"
      :progress-state="progressState"
      :progress-percent="progressPercent"
      :current-job-id="currentJobId"
      :job-phases="jobPhases"
      :job-batches="jobBatches"
      :job-stats="jobStats"
      :scan-runner="scanRunner"
      :code-smells-progress-title="codeSmellsProgressTitle"
      @stop="handleStop"
    />

    <!-- Empty state when no cached results exist (#1458) -->
    <div v-if="!analyzing && !scanRunner.running.value && !hasAnyResults" class="empty-state-container">
      <EmptyState
        icon="database"
        :title="$t('analytics.codebase.empty.title')"
        :message="$t('analytics.codebase.empty.description')"
      >
        <template #actions>
          <BaseButton variant="primary" @click="indexCodebase">
            <Icon name="database" />
            {{ $t('analytics.codebase.buttons.indexNow') }}
          </BaseButton>
        </template>
      </EmptyState>
    </div>

    <!-- Enhanced Analytics Dashboard Cards (#1469) -->
    <CodebaseOverviewPanel
      :system-overview="systemOverview"
      :communication-patterns="communicationPatterns"
      :code-quality="codeQuality"
      :performance-metrics="performanceMetrics"
      @load-system-overview="loadSystemOverview"
      @load-communication-patterns="loadCommunicationPatterns"
      @load-code-quality="loadCodeQuality"
      @load-performance-metrics="loadPerformanceMetrics"
      :real-time-enabled="realTimeEnabled" @export="handleExportSection"
      :loading="{ overview: systemOverviewLoading, communication: communicationPatternsLoading, quality: codeQualityLoading, performance: performanceMetricsLoading }"
      :errors="{ overview: systemOverviewError, communication: communicationPatternsError, quality: codeQualityError, performance: performanceMetricsError }"
    />

    <!-- Traditional Analytics Section -->
    <div class="analytics-section">
      <!-- Real-time Toggle -->
      <div class="real-time-controls">
        <label class="toggle-switch">
          <input type="checkbox" v-model="realTimeEnabled" @change="toggleRealTime">
          <span class="toggle-slider"></span>
          {{ $t('analytics.codebase.actions.realTimeUpdates') }}
        </label>
        <BaseButton variant="secondary" size="sm" @click="refreshAllMetrics">
          <Icon name="sync-alt" /> {{ $t('analytics.codebase.actions.refreshAll') }}
        </BaseButton>
      </div>

      <!-- Issue #1579: Stats + Charts section extracted to CodebaseChartsSection -->
      <CodebaseChartsSection
        :codebase-stats="codebaseStats"
        :chart-data="chartData"
        :chart-data-loading="chartDataLoading"
        :chart-data-error="chartDataError"
        :unified-report-loading="unifiedReportLoading"
        :unified-report-error="unifiedReportError"
        :selected-category="selectedCategory"
        :available-categories="availableCategories"
        :analyzing="analyzing"
        @export-section="handleExportSection" @refresh-stats="reread('statistics', getCodebaseStats)" :stats-loading="refreshing.statistics"
        @load-unified-report="loadUnifiedReport"
        @load-chart-data="loadChartData"
        @update:selected-category="selectedCategory = $event"
        @index-codebase="indexCodebase"
      />

      <!-- Dependency Analysis, Import Tree, Function Call Graph (#1469) -->
      <CodebaseDependenciesPanel
        :dependency-data="dependencyData"
        :dependency-loading="dependencyLoading"
        :dependency-error="dependencyError ?? ''"
        :import-tree-data="importTreeData ?? []"
        :import-tree-loading="importTreeLoading"
        :import-tree-error="importTreeError ?? ''"
        :call-graph-data="callGraphData"
        :call-graph-summary="callGraphSummary"
        :call-graph-orphaned="callGraphOrphaned"
        :call-graph-loading="callGraphLoading"
        :call-graph-error="callGraphError" :scan-reason="canRunSourceScan ? '' : $t('analytics.codebase.impact.needsSource')"
        @load-dependency-data="loadDependencyData"
        @load-import-tree="loadImportTreeData"
        @load-call-graph="loadCallGraphData"
        @file-navigate="handleFileNavigate"
        @function-select="handleFunctionSelect"
        @export="(fmt: string) => exportSection('dependencies', fmt as 'md' | 'json')"
        @export-import-tree="(fmt: string) => exportSection('import-tree', fmt as 'md' | 'json')" @export-call-graph="(fmt: string) => exportSection('call-graph', fmt as 'md' | 'json')"
        :dependency-refreshing="refreshing.dependencies" :import-tree-refreshing="refreshing.importTree"
        @refresh-dependency-data="reread('dependencies', loadCachedDependencies)" @refresh-import-tree="reread('importTree', loadCachedImportTree)"
      />

      <!-- Issue #1579: Problems Report extracted to ProblemsReportSection -->
      <ProblemsReportSection
        :problems="problemsReport" :error="problemsError" :loading="refreshing.problems"
        @refresh="reread('problems', getProblemsReport)"
        @export="(fmt: string) => exportSection('problems', fmt as 'md' | 'json')"
      />

      <!-- Code Intelligence: Anti-Pattern / Code Smells Report (#1469, #184) -->
      <CodeSmellsSection
        :smells="smellsForPanel" :error="smellsError" :loading="smellsLoading" :stale="smellsStale" :code-health-score="codeHealthScore"
        :category="smellCategory" @update:category="selectSmellCategory" @refresh="loadSmellProblems" @run="runCodeSmellAnalysis" :latest-run="!!codeSmellsReport" :run-findings="codeSmellsRunFindings" :run-error="codeSmellsRunError" :health-error="codeHealthScoreError" @retry-health="getCodeHealthScore" :running="analyzingCodeSmells"
        @export="(fmt: string) => exportSection('code-smells', fmt as 'md' | 'json')"
      />

      <!-- Code Intelligence Analysis (#1469, #566) -->
      <CodebaseSecurityPanel
        :security-findings="codeIntelSecurityFindings"
        :performance-findings="codeIntelPerformanceFindings"
        :redis-findings="codeIntelRedisFindings"
        :findings-loading="codeIntelFindingsLoading"
        :analysis-loading="codeIntelLoading"
        :total-findings="codeIntelTotalFindings" :exportable="!!codeFindingsExport" :rereading="rereadingFindings" @reread="rereadFindings"
        @run-analysis="runCodeIntelligenceAnalysis" @retry="retryCodeIntelligence" :file-scopes="codeIntelFileScopes" :scan-reason="canRunSourceScan ? '' : $t('analytics.codebase.impact.needsSource')"
        @scan-file="handleFileScan" :file-scanning="fileScanRunning"
        :error="securityFindingsError || performanceFindingsError || redisOptimizationsError || fileScanError || ''"
        @export="(fmt: string) => exportSection('code-findings', fmt as 'md' | 'json')"
      />

      <!-- Impact Analysis (#13506): what transitively calls a node. It owns its own query and
           fetch; the route requires the code source, so the view's scoper is passed (#21010). -->
      <CodebaseImpactPanel
        :with-source-id="withSourceId" @run="impactRun = $event"
        @export="(fmt: string) => exportSection('change-impact', fmt as 'md' | 'json')"
      />

      <!-- Duplicate Code Analysis (#1469, #184) -->
      <DuplicatesSection
        :duplicates="duplicateAnalysis"
        :scan-state="duplicateScanState"
        :loading="loadingProgress.duplicates || refreshing.duplicates"
        @refresh="reread('duplicates', loadCachedDuplicates)" @scan="getDuplicatesData"
        @export="(fmt: string) => exportSection('duplicates', fmt as 'md' | 'json')"
      />

      <!-- Function Declarations (#1469, #184) -->
      <DeclarationsSection
        :declarations="declarationsForPanel" :error="declarationsError" :loading="loadingProgress.declarations || refreshing.declarations"
        @refresh="reread('declarations', loadDeclarations)"
        @export="(fmt: string) => exportSection('declarations', fmt as 'md' | 'json')"
      />

      <!-- Hardcoded Values (#5277: wire orphan data flow) -->
      <HardcodesSection
        :hardcodes="hardcodeAnalysis" :error="hardcodesError"
        :loading="loadingProgress.hardcodes || refreshing.hardcodes" @refresh="reread('hardcodes', loadHardcodes)"
        @export="(fmt: string) => exportSection('hardcodes', fmt as 'md' | 'json')"
      />

      <!-- Issue #527: API Endpoint Checker Section (#1469: extracted to CodebaseApiEndpointsPanel) -->
      <CodebaseApiEndpointsPanel
        :analysis="apiEndpointAnalysis"
        :loading="loadingApiEndpoints"
        :error="apiEndpointsError"
        @refresh="getApiEndpointCoverage" :blocked-reason="canRunSourceScan ? '' : $t('analytics.codebase.impact.needsSource')"
        @export="(fmt: string) => exportSection('api-endpoints', fmt as 'md' | 'json')"
      />

            <!-- Issue #244: Cross-Language Pattern Analysis Section (#1469: extracted to CodebaseCrossLanguagePanel) -->
      <CodebaseCrossLanguagePanel
        :analysis="crossLanguageAnalysis"
        :loading="loadingCrossLanguage"
        :error="crossLanguageError"
        @refresh="retryCrossLanguage" @read-again="getCrossLanguageAnalysis"
        @run-full-scan="runCrossLanguageAnalysis" :scanning="loadingFullScan" :blocked-reason="canRunSourceScan ? '' : $t('analytics.codebase.impact.needsSource')"
        @export="(fmt: string) => exportSection('cross-language', fmt as 'md' | 'json')"
      />

            <!-- Issue #208: Code Pattern Analysis Section -->
      <PatternAnalysis
        ref="patternAnalysisRef"
        :root-path="rootPath"
        :auto-load="true"
        :with-source-id="withSourceId"
        @analysis-complete="onPatternAnalysisComplete" @results="patternResults = $event"
        @export="(fmt: string) => exportSection('pattern-analysis', fmt as 'md' | 'json')"
        @error="onPatternAnalysisError"
      />

      <!-- Issue #538: Config Duplicates Detection Section (#1469: extracted to CodebaseConfigDuplicatesPanel) -->
      <CodebaseConfigDuplicatesPanel
        :analysis="configDuplicatesAnalysis"
        :loading="loadingConfigDuplicates"
        :error="configDuplicatesError"
        @refresh="loadConfigDuplicates" :blocked-reason="canRunSourceScan ? '' : $t('analytics.codebase.impact.needsSource')"
        @export="(fmt: string) => exportSection('config-duplicates', fmt as 'md' | 'json')"
      />

            <!-- Issue #538: Bug Prediction Section (#1469: extracted to CodebaseBugPredictionPanel) -->
      <CodebaseBugPredictionPanel
        :analysis="bugPredictionAnalysis"
        :loading="loadingBugPrediction || refreshing.bugPrediction"
        :error="bugPredictionError" :scan-failed="bugPredictionScanFailed"
        :was-interrupted="bugPredictionTask.wasInterrupted.value"
        :task-current-step="bugPredictionTask.taskStatus.value?.current_step"
        :task-progress="bugPredictionTask.taskStatus.value?.progress"
        @refresh="reread('bugPrediction', loadCachedBugPrediction)" @scan="loadBugPrediction" :scan-reason="canRunBugPrediction ? '' : $t('analytics.codebase.impact.needsSource')"
        @export="(fmt: string) => exportSection('bug-prediction', fmt as 'md' | 'json')"
      />

            <!-- Issue #538: Code Intelligence Scores Section (#1469: extracted to CodebaseIntelligenceScoresPanel) -->
      <CodebaseIntelligenceScoresPanel
        :root-path="rootPath"
        :security-score="securityScore"
        :security-loading="loadingSecurityScore || refreshing.security"
        :security-error="securityScoreError ?? ''" :security-scan-failed="securityScanFailed"
        :security-findings="securityFindings"
        :security-findings-loading="loadingSecurityFindings"
        :performance-score="performanceScore"
        :performance-loading="loadingPerformanceScore"
        :performance-error="performanceScoreError ?? ''"
        :performance-findings="performanceFindings"
        :performance-findings-loading="loadingPerformanceFindings"
        :redis-health="redisHealth"
        :redis-loading="loadingRedisHealth"
        :redis-error="redisHealthError"
        :redis-optimizations="redisOptimizations"
        :redis-optimizations-loading="loadingRedisOptimizations"
        :health-score="codeIntelHealthScore"
        :quality-score="codeIntelQualityScore"
        :suggestions="codeIntelSuggestions"
        @refresh-all="() => { reread('security', loadCachedSecurityScore); loadPerformanceScore(); loadRedisHealth(); codeIntelGetHealthScore(); codeIntelGetQualityScore() }"
        @refresh-security="reread('security', loadCachedSecurityScore)" @scan-security="loadSecurityScore" :scan-reason="canRunSourceScan ? '' : $t('analytics.codebase.impact.needsSource')"
        :health-loading="codeIntelHealthScoreLoading" :health-error="codeIntelHealthScoreError" :quality-loading="codeIntelQualityScoreLoading" :quality-error="codeIntelQualityScoreError"
        :security-findings-error="securityFindingsError ?? ''" :performance-findings-error="performanceFindingsError ?? ''" :redis-optimizations-error="redisOptimizationsError ?? ''" :file-scopes="codeIntelFileScopes"
        @refresh-performance="loadPerformanceScore"
        @refresh-redis="loadRedisHealth"
        @load-security-findings="loadSecurityFindings"
        @load-performance-findings="loadPerformanceFindings"
        @load-redis-optimizations="loadRedisOptimizations"
        @load-health-score="codeIntelGetHealthScore"
        @load-quality-score="() => codeIntelGetQualityScore()"
        @history="storedAnalyses = $event"
        @export="(fmt: string) => exportSection('code-intelligence', fmt as 'md' | 'json')"
      />

            <!-- Issue #538: Environment Analysis Section (#1469: extracted to CodebaseEnvironmentPanel) -->
      <CodebaseEnvironmentPanel
        :analysis="environmentAnalysis"
        :loading="loadingEnvAnalysis"
        :error="envAnalysisError"
        :use-ai-filtering="useAiFiltering"
        :ai-filtering-model-state="aiFilteringModelState"
        :ai-filtering-priority="aiFilteringPriority"
        :llm-filtering-result="llmFilteringResult"
        @refresh="loadEnvironmentAnalysis" :blocked-reason="canRunEnvironmentAnalysis ? '' : $t('analytics.codebase.sectionHeader.needsSourcePath')"
        @export="(fmt: string) => exportSection('environment', fmt as 'md' | 'json')"
        @update:use-ai-filtering="useAiFiltering = $event"
        @update:ai-filtering-priority="aiFilteringPriority = $event"
      />

            <!-- Issue #248: Code Ownership and Expertise Map Section (#1469: extracted to CodebaseOwnershipPanel) -->
      <CodebaseOwnershipPanel
        :analysis="ownershipAnalysis"
        :loading="loadingOwnership"
        :error="ownershipError"
        @refresh="loadOwnershipAnalysis" :blocked-reason="canRunOwnershipAnalysis ? '' : $t('analytics.codebase.sectionHeader.needsSourcePath')"
        @export="(fmt: string) => exportSection('ownership', fmt as 'md' | 'json')"
      />
    </div>

    <!-- Issue #1133: Knowledge Base Opt-in Banner (#20513: needs a selected source) -->
    <KnowledgeBaseOptIn
      v-if="showKnowledgeBaseOptIn"
      :adding="knowledgeBaseAdding"
      :has-source="!!selectedSource"
      @add="addToKnowledgeBase"
      @dismiss="showKnowledgeBaseOptIn = false"
    />

    <!-- Issue #1133: Source Manager Panel -->
    <SourceManager
      v-if="showSourceManager"
      :selected-source-id="selectedSource?.id ?? null"
      :visible="showSourceManager"
      :project-labels="codeSourceProjectMap"
      @select-source="handleSelectSource"
      @open-add-source="showAddSourceModal = true; showSourceManager = false"
      @edit-source="handleEditSource"
      @share-source="handleShareSource"
      @close="showSourceManager = false"
    />

    <!-- Issue #1133: Add / Edit Source Modal -->
    <AddSourceModal
      v-if="showAddSourceModal"
      :visible="showAddSourceModal"
      :source="editTargetSource"
      @saved="handleSourceSaved"
      @close="showAddSourceModal = false; editTargetSource = null"
    />

    <!-- Issue #1133: Share Source Modal -->
    <ShareSourceModal
      v-if="showShareSourceModal"
      :visible="showShareSourceModal"
      :source="shareTargetSource"
      @saved="handleShareSaved"
      @close="showShareSourceModal = false; shareTargetSource = null"
    />

    <!-- Issue #3436: Per-project sub-tab navigation and child route outlet -->
    <div v-if="route.params.sourceId" class="project-sub-tabs-container">
      <nav class="project-sub-tabs" :aria-label="$t('analytics.codebase.tabs.ariaLabel', 'Project analytics')">
        <router-link
          :to="`/analytics/codebase/${route.params.sourceId}`"
          class="project-sub-tab"
          :class="{ 'project-sub-tab-active': isOverviewTabActive }"
          :aria-current="isOverviewTabActive ? 'page' : undefined"
        >
          <svg class="sub-tab-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z" />
          </svg>
          <span>{{ $t('analytics.codebase.tabs.overview', 'Overview') }}</span>
        </router-link>
        <router-link
          :to="`/analytics/codebase/${route.params.sourceId}/code-quality`"
          class="project-sub-tab"
          :class="{ 'project-sub-tab-active': isCodeQualityTabActive }"
          :aria-current="isCodeQualityTabActive ? 'page' : undefined"
        >
          <svg class="sub-tab-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
          </svg>
          <span>{{ $t('analytics.codebase.tabs.codeQuality', 'Code Quality') }}</span>
        </router-link>
        <router-link
          :to="`/analytics/codebase/${route.params.sourceId}/code-review`"
          class="project-sub-tab"
          :class="{ 'project-sub-tab-active': isCodeReviewTabActive }"
          :aria-current="isCodeReviewTabActive ? 'page' : undefined"
        >
          <svg class="sub-tab-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z" />
          </svg>
          <span>{{ $t('analytics.codebase.tabs.codeReview', 'Code Review') }}</span>
        </router-link>
        <router-link
          :to="`/analytics/codebase/${route.params.sourceId}/evolution`"
          class="project-sub-tab"
          :class="{ 'project-sub-tab-active': isEvolutionTabActive }"
          :aria-current="isEvolutionTabActive ? 'page' : undefined"
        >
          <svg class="sub-tab-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 7h8m0 0v8m0-8l-8 8-4-4-6 6" />
          </svg>
          <span>{{ $t('analytics.codebase.tabs.evolution', 'Evolution') }}</span>
        </router-link>
        <router-link
          :to="`/analytics/codebase/${route.params.sourceId}/code-generation`"
          class="project-sub-tab"
          :class="{ 'project-sub-tab-active': isCodeGenerationTabActive }"
          :aria-current="isCodeGenerationTabActive ? 'page' : undefined"
        >
          <svg class="sub-tab-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z" />
          </svg>
          <span>{{ $t('analytics.codebase.tabs.codeGeneration', 'Code Generation') }}</span>
        </router-link>
      </nav>

      <!-- Child route view renders here when a sub-tab is active -->
      <router-view v-if="!isOverviewTabActive" class="project-sub-tab-view" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
/**
 * CodebaseAnalytics.vue - Orchestration Layer
 *
 * Issues #2228, #2230: Script section refactored into composables.
 * This file now serves as the wiring layer connecting composables
 * to the template, child component events, and lifecycle hooks.
 *
 * Composables:
 *   useSourceRegistry     - Source selection, CRUD, knowledge base opt-in
 *   useAnalyticsDataFetchers - Stats, problems, charts, dependencies, duplicates
 *   useCodeIntelAnalysis   - Security/performance/redis scores, code smells, cross-language
 *   useAnalyticsDebug      - NPU test, endpoint tests, state inspection, display utilities
 *   useIndexingJob         - Indexing job polling, progress, cancellation (pre-existing)
 *   useDashboardLoaders    - Dashboard overview panel loaders (pre-existing)
 *   useCodebaseExport      - Report/section export (pre-existing)
 */
import Icon from '@/components/ui/Icon.vue'
import { ref, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import EmptyState from '@/components/ui/EmptyState.vue'
import PatternAnalysis from '@/components/analytics/PatternAnalysis.vue'
import KnowledgeBaseOptIn from '@/components/analytics/KnowledgeBaseOptIn.vue'
import { useNotificationBus } from '@/composables/useNotificationBus'
import { useSectionExports } from '@/composables/analytics/useSectionExports'
import { useSectionRefresh } from '@/composables/analytics/useSectionRefresh'
import type { ScanDefinition } from '@/composables/useAnalyticsScanRunner'
import type { PatternAnalysisReport } from '@/composables/usePatternAnalysis'
import { useIndexingJob } from '@/composables/analytics/useIndexingJob'
import { useDashboardLoaders } from '@/composables/analytics/useDashboardLoaders'
import { useSourceRegistry } from '@/composables/analytics/useSourceRegistry'
import { useProjectRepoLabels } from '@/composables/analytics/useProjectRepoLabels'
import { useAnalyticsDataFetchers } from '@/composables/analytics/useAnalyticsDataFetchers'
import { openProjectPage } from '@/composables/analytics/openProjectPage'
import { clearDuplicateResults } from '@/composables/analytics/duplicatePayload'
import CodebaseProjectHeader from '@/components/analytics/CodebaseProjectHeader.vue'
import { useCodeIntelAnalysis } from '@/composables/analytics/useCodeIntelAnalysis'
import { useCodebaseLastResults } from '@/composables/analytics/useCodebaseLastResults'
import { useAnalyticsDebug } from '@/composables/analytics/useAnalyticsDebug'
import { useProjectSubTabs } from '@/composables/analytics/useProjectSubTabs'
import { createLogger } from '@/utils/debugUtils'
// Issue #1133: Code Source Registry Components
import CodebaseOverviewPanel from '@/components/analytics/CodebaseOverviewPanel.vue'
import CodebaseDependenciesPanel from '@/components/analytics/CodebaseDependenciesPanel.vue'
import CodebaseSecurityPanel from '@/components/analytics/CodebaseSecurityPanel.vue'
import CodebaseImpactPanel from '@/components/analytics/CodebaseImpactPanel.vue'
import CodeSmellsSection from '@/components/analytics/CodeSmellsSection.vue'
import DuplicatesSection from '@/components/analytics/DuplicatesSection.vue'
import DeclarationsSection from '@/components/analytics/DeclarationsSection.vue'
import HardcodesSection from '@/components/analytics/HardcodesSection.vue'
import SourceManager from '@/components/analytics/SourceManager.vue'
import AddSourceModal from '@/components/analytics/AddSourceModal.vue'
import ShareSourceModal from '@/components/analytics/ShareSourceModal.vue'
import ProblemsReportSection from '@/components/analytics/ProblemsReportSection.vue'
import AnalyticsProgressSection from '@/components/analytics/AnalyticsProgressSection.vue'
import AnalyticsHeaderControls from '@/components/analytics/AnalyticsHeaderControls.vue'
// Issue #1469: Extracted panel sub-components
import CodebaseApiEndpointsPanel from '@/components/analytics/panels/CodebaseApiEndpointsPanel.vue'
import CodebaseCrossLanguagePanel from '@/components/analytics/panels/CodebaseCrossLanguagePanel.vue'
import CodebaseConfigDuplicatesPanel from '@/components/analytics/panels/CodebaseConfigDuplicatesPanel.vue'
import CodebaseBugPredictionPanel from '@/components/analytics/panels/CodebaseBugPredictionPanel.vue'
import CodebaseIntelligenceScoresPanel from '@/components/analytics/panels/CodebaseIntelligenceScoresPanel.vue'
import CodebaseEnvironmentPanel from '@/components/analytics/panels/CodebaseEnvironmentPanel.vue'
import CodebaseOwnershipPanel from '@/components/analytics/panels/CodebaseOwnershipPanel.vue'
import CodebaseChartsSection from '@/components/analytics/panels/CodebaseChartsSection.vue'

const logger = createLogger('CodebaseAnalytics')

// i18n + routing
const { t } = useI18n()
const route = useRoute()
const analyticsRouter = useRouter()

// Issue #3436: Sub-tab active-state computed properties
const { isOverviewTabActive, isCodeQualityTabActive, isCodeReviewTabActive, isEvolutionTabActive, isCodeGenerationTabActive } = useProjectSubTabs(route)

// Toast notifications
const { showToast } = useNotificationBus()

// Notification helper
const notify = (message: string, type: 'info' | 'success' | 'warning' | 'error' = 'info') => {
  showToast(message, type, type === 'error' ? 5000 : 3000)
}

// =============================================
// Composable 1: Source Registry (#2230)
// =============================================
const {
  rootPath,
  selectedSource,
  showSourceManager,
  showAddSourceModal,
  showShareSourceModal,
  editTargetSource,
  shareTargetSource,
  showKnowledgeBaseOptIn,
  knowledgeBaseAdding,
  sourceIdParam,
  sourceIdQuery,
  withSourceId,
  loadSources,
  loadSourceById,
  handleSelectSource,
  handleSourceSaved,
  handleShareSaved,
  handleEditSource,
  handleShareSource,
  addToKnowledgeBase,
  STORAGE_KEY_PATH,
} = useSourceRegistry({ t, showToast, notify })
const { codeSourceProjectMap, selectedSourceProject, loadProjectRepoMap } = useProjectRepoLabels(selectedSource)

const analyzing = ref(false)

// =============================================
// Composable 2: Analytics Data Fetchers (#2230)
// =============================================
const {
  scanRunner,
  codebaseStats,
  problemsReport,
  duplicateAnalysis,
  duplicateScanState,
  declarationAnalysis,
  hardcodeAnalysis,
  runState, unifiedReport,
  problemsError, declarationsError, hardcodesError,
  loadingProgress,
  chartData,
  chartDataLoading,
  chartDataError,
  unifiedReportLoading,
  unifiedReportError,
  selectedCategory,
  callGraphData,
  callGraphSummary,
  callGraphOrphaned,
  callGraphLoading,
  callGraphError,
  dependencyData,
  dependencyLoading,
  dependencyError,
  importTreeData,
  importTreeLoading,
  importTreeError,
  progressPercent,
  progressStatus, progressState, reportStatus, reportScanRun,
  hasAnyResults,
  availableCategories,
  smellsForPanel, smellsExport, smellsStale, smellsError, smellsLoading, smellCategory, selectSmellCategory, loadSmellProblems, resetSmells,
  declarationsForPanel,
  loadChartData,
  loadUnifiedReport,
  loadCallGraphData,
  handleFileNavigate,
  handleFunctionSelect,
  loadDeclarations,
  loadDependencyData,
  loadImportTreeData,
  getCodebaseStats,
  getProblemsReport,
  getDeclarationsData,
  getDuplicatesData,
  getHardcodesData,
  loadCachedAnalyticsData, loadCachedDuplicates, loadCachedDependencies, loadCachedImportTree, loadHardcodes,
  runAllAnalysisScans,
} = useAnalyticsDataFetchers({
  rootPath,
  sourceIdParam,
  sourceIdQuery,
  withSourceId,
  analyzing,
  t,
  showToast,
  notify,
})

// =============================================
// Composable 3: Code Intel Analysis (#2230)
// =============================================
const codeIntel = useCodeIntelAnalysis({
  rootPath,
  sourceIdParam,
  sourceIdQuery,
  withSourceId,
  analyzing,
  t,
  showToast,
  notify,
})
const {
  codeIntelLoading,
  codeIntelSecurityFindings,
  codeIntelPerformanceFindings,
  codeIntelRedisFindings,
  codeIntelFindingsLoading,
  codeIntelTotalFindings,
  codeIntelHealthScore,
  codeIntelQualityScore,
  codeIntelSuggestions,
  codeFindingsExport, intelligenceScoresExport, storedAnalyses,
  codeIntelGetHealthScore,
  codeIntelGetQualityScore,
  runCodeIntelligenceAnalysis,
  handleFileScan,
  codeHealthScore,
  analyzingCodeSmells,
  codeSmellsProgressTitle,
  exportingReport,
  clearingCache,
  clearCache: clearCache_composable,
  runCodeSmellAnalysis,
  getCodeHealthScore,
  securityScore,
  loadingSecurityScore,
  securityScoreError, securityScanFailed,
  performanceScore,
  loadingPerformanceScore,
  performanceScoreError,
  redisHealth,
  loadingRedisHealth,
  redisHealthError,
  loadSecurityScore,
  loadPerformanceScore,
  loadRedisHealth,
  securityFindings,
  loadingSecurityFindings,
  performanceFindings,
  loadingPerformanceFindings,
  redisOptimizations,
  loadingRedisOptimizations,
  loadSecurityFindings,
  loadPerformanceFindings,
  loadRedisOptimizations,
  apiEndpointAnalysis,
  loadingApiEndpoints,
  apiEndpointsError,
  loadApiEndpointAnalysis,
  getApiEndpointCoverage,
  configDuplicatesAnalysis,
  loadingConfigDuplicates,
  configDuplicatesError,
  loadConfigDuplicates,
  bugPredictionTask,
  bugPredictionAnalysis,
  loadingBugPrediction,
  bugPredictionError, bugPredictionScanFailed,
  loadBugPrediction,
  loadCachedBugPrediction,
  loadCachedSecurityScore,
  environmentAnalysis,
  loadingEnvAnalysis,
  envAnalysisError,
  useAiFiltering,
  aiFilteringModelState,
  aiFilteringPriority,
  llmFilteringResult,
  loadEnvironmentAnalysis,
  ownershipAnalysis,
  loadingOwnership,
  ownershipError,
  loadOwnershipAnalysis,
  crossLanguageAnalysis,
  loadingCrossLanguage,
  crossLanguageError,
  getCrossLanguageAnalysis,
  runCrossLanguageAnalysis, retryCrossLanguage, loadStoredCrossLanguage, loadingFullScan,
  canRunSourceScan, canRunBugPrediction, canRunEnvironmentAnalysis, canRunOwnershipAnalysis,
  codeIntelHealthScoreLoading, codeIntelHealthScoreError, codeIntelQualityScoreLoading, codeIntelQualityScoreError, securityFindingsError, performanceFindingsError, redisOptimizationsError, fileScanError, fileScanRunning, retryCodeIntelligence, codeIntelFileScopes,
  codeSmellsRunFindings, codeSmellsRunError, codeSmellsReport, codeHealthScoreError,
} = codeIntel
const { loadLastResults, rereadFindings, rereadingFindings } = useCodebaseLastResults({ sourceId: () => sourceIdQuery.value.source_id ?? '', intel: codeIntel, callGraph: { data: callGraphData, summary: callGraphSummary, orphaned: callGraphOrphaned, loading: callGraphLoading } })

// =============================================
// Composable 4: Dashboard Loaders (pre-existing)
// =============================================
const {
  systemOverview,
  communicationPatterns,
  codeQuality,
  performanceMetrics,
  realTimeEnabled,
  refreshInterval,
  loadSystemOverview,
  loadCommunicationPatterns,
  loadCodeQuality,
  loadPerformanceMetrics,
  refreshAllMetrics,
  toggleRealTime,
  systemOverviewError, communicationPatternsError, codeQualityError, performanceMetricsError, systemOverviewLoading, communicationPatternsLoading, codeQualityLoading, performanceMetricsLoading,
} = useDashboardLoaders({
  withSourceId,
  additionalRefreshCallbacks: () => [
    getCodebaseStats, getProblemsReport, loadDeclarations, loadSmellProblems, loadCachedDuplicates, loadHardcodes, loadChartData,
    loadCachedDependencies, loadCachedImportTree, loadCachedBugPrediction, loadCachedSecurityScore, loadStoredCrossLanguage, loadLastResults, async () => patternAnalysisRef.value?.loadCachedData(),
  ].map(async (load) => { await load() }), liveReads: () => [getCodebaseStats()],
})

// =============================================
// Composable 5: Indexing Job (pre-existing)
// Initialized before useAnalyticsDebug so real refs are available (#2259)
// =============================================
const {
  currentJobId,
  currentJobStatus,
  jobPhases,
  jobBatches,
  jobStats,
  checkCurrentIndexingJob,
  stopJobPolling,
  cancelIndexingJob,
  indexCodebase,
} = useIndexingJob({
  rootPath,
  analyzing,
  progressPercent,
  progressStatus, reportStatus,
  selectedSource,
  withSourceId,
  sourceKey: () => sourceIdParam.value,
  notify,
  t,
  problemsReport,
  codebaseStats,
  declarationAnalysis,
  duplicateAnalysis,
  hardcodeAnalysis,
  chartData,
  runState,
  showKnowledgeBaseOptIn,
  onIndexComplete: () => runAllAnalysisScans(codeIntelFullScans()),
  storageKeyPath: STORAGE_KEY_PATH,
})

// =============================================
// Composable 6: Analytics Debug (#2230)
// Initialized after useIndexingJob so it receives real refs (#2259)
// =============================================
const {
  testNpuConnection,
  testAllEndpoints,
  testDataState,
  resetState,
} = useAnalyticsDebug({
  rootPath,
  analyzing,
  progressStatus,
  currentJobId,
  currentJobStatus,
  progressPercent,
  codebaseStats,
  problemsReport,
  declarationAnalysis,
  duplicateAnalysis,
  stopJobPolling,
  withSourceId,
  t,
  notify,
})

// =============================================
// Composable 7: Export (pre-existing)
// =============================================
const { exportReport, exportSection, handleExportSection, impactRun, patternResults } = useSectionExports({
  selectedSource, exportingReport, progressStatus, reportStatus, withSourceId, notify, t,
  bugPredictionAnalysis, smellsExport, problemsReport, duplicateAnalysis, declarationAnalysis, apiEndpointAnalysis,
  crossLanguageAnalysis, configDuplicatesAnalysis, intelligenceScoresExport, codeFindingsExport, dependencyData,
  environmentAnalysis, codebaseStats, ownershipAnalysis, hardcodeAnalysis, systemOverview, communicationPatterns, codeQuality, performanceMetrics, chartData, unifiedReport, importTreeData, callGraphData, callGraphSummary,
  callGraphOrphaned,
})
const { refreshing, reread } = useSectionRefresh()

// =============================================
// Orchestration: Event Handlers + Lifecycle
// =============================================

// #2258: Bridge code-intel scans into the data-fetcher scan orchestrator.
// loadCachedAnalyticsData uses lighter cached loaders; runAllAnalysisScans
// uses full re-fetch triggers after indexing completes.
// #20491: opening the page starts no scan, so only loaders that read stored results run here.
const codeIntelExtraScans = (): ScanDefinition[] => [
  { id: 'bugPrediction', label: t('analytics.codebase.scans.bugPrediction'), run: async () => { await loadCachedBugPrediction() } },
  { id: 'security', label: t('analytics.codebase.scans.security'), run: async () => { await loadCachedSecurityScore() } },
  { id: 'crossLanguage', label: t('analytics.codebase.scans.crossLanguage'), run: async () => { await getCrossLanguageAnalysis() } },
]

const codeIntelFullScans = (): ScanDefinition[] => [
  { id: 'configDuplicates', label: t('analytics.codebase.scans.configDuplicates'), run: async () => { await loadConfigDuplicates() } },
  { id: 'apiEndpoints', label: t('analytics.codebase.scans.apiEndpoints'), run: async () => { await loadApiEndpointAnalysis() } },
  { id: 'bugPrediction', label: t('analytics.codebase.scans.bugPrediction'), run: async () => { await loadBugPrediction() } },
  { id: 'security', label: t('analytics.codebase.scans.security'), run: async () => { await loadSecurityScore() } },
  { id: 'performance', label: t('analytics.codebase.scans.performance'), run: async () => { await loadPerformanceScore() } },
  { id: 'redis', label: t('analytics.codebase.scans.redis'), run: async () => { await loadRedisHealth() } },
  { id: 'environment', label: t('analytics.codebase.scans.environment'), run: async () => { await loadEnvironmentAnalysis() } },
  { id: 'ownership', label: t('analytics.codebase.scans.ownership'), run: async () => { await loadOwnershipAnalysis() } },
  { id: 'crossLanguage', label: t('analytics.codebase.scans.crossLanguage'), run: async () => { await getCrossLanguageAnalysis() } },
  { id: 'codeIntelligence', label: t('analytics.codebase.scans.codeIntelligence'), run: async () => { await runCodeIntelligenceAnalysis() } },
]

// Issue #208: Pattern Analysis component ref
interface PatternAnalysisComponent {
  runAnalysis: () => Promise<void>; loadCachedData: () => Promise<boolean>
  error?: string
}
const patternAnalysisRef = ref<PatternAnalysisComponent | null>(null)

// Stop all running operations
const handleStop = () => {
  if (analyzing.value && currentJobId.value) {
    cancelIndexingJob()
  }
  if (scanRunner.running.value) {
    scanRunner.cancel()
  }
}

// Clear analysis cache — delegates to useCodeIntelAnalysis.clearCache (#6068)
const clearCache = () =>
  clearCache_composable(withSourceId, () => {
    codebaseStats.value = null
    problemsReport.value = []
    declarationAnalysis.value = []; clearDuplicateResults(duplicateAnalysis)
    hardcodeAnalysis.value = []
    chartData.value = null; resetSmells()
    progressStatus.value = t('analytics.codebase.status.cacheCleared')
  })

// Run full analysis with scan runner
const runFullAnalysis = async () => {
  await scanRunner.runAll([
    { id: 'indexing', label: t('analytics.codebase.scans.indexing'), run: () => indexCodebase() },
    {
      id: 'patterns',
      label: t('analytics.codebase.scans.patterns'),
      run: async () => {
        if (patternAnalysisRef.value?.runAnalysis) {
          await patternAnalysisRef.value.runAnalysis()
          if (patternAnalysisRef.value?.error) {
            throw new Error(patternAnalysisRef.value.error)
          }
        } else {
          throw new Error('Component not ready')
        }
      },
    },
  ])
  // A background task, so not a counted step: the panel shows how it ends. Not started after Stop.
  if (!scanRunner.cancelled.value) void runCrossLanguageAnalysis()
  reportScanRun(scanRunner)
  if (scanRunner.failedCount.value > 0) {
    const failedNames = scanRunner.results.value
      .filter(r => r.status === 'failed')
      .map(r => r.label)
      .join(', ')
    logger.warn(`Full analysis partial failure: ${failedNames}`)
  }
}

// Pattern analysis event handlers
const onPatternAnalysisComplete = (report: PatternAnalysisReport) => {
  logger.info('Pattern analysis complete:', report?.analysis_summary)
  notify(t('analytics.codebase.notify.patternAnalysisComplete', { count: report?.analysis_summary?.total_patterns_found || 0 }), 'success')
}

const onPatternAnalysisError = (message: string) => {
  logger.error('Pattern analysis error:', message)
  notify(t('analytics.codebase.notify.patternAnalysisError', { error: message }), 'error')
}

// =============================================
// Lifecycle Hooks
// =============================================
// #21474: the open sequence stops after any await the page did not survive (see openProjectPage).
let isUnmounted = false
onMounted(() => openProjectPage({
  sourceId: route.params.sourceId as string | undefined,
  pageOpen: () => !isUnmounted,
  leave: () => { analyticsRouter.replace({ name: 'analytics-codebase' }) },
  beforeSourceLoad: () => { void loadProjectRepoMap() }, // GH#11129: labels populate even if the source does not load
  loadSourceById,
  checkCurrentIndexingJob: () => checkCurrentIndexingJob(),
  loadPageResults: () => {
    loadCachedAnalyticsData(codeIntelExtraScans())
    // #2390: Auto-load overview dashboard cards on page visit
    loadSystemOverview(); loadCommunicationPatterns(); loadCodeQuality(); loadPerformanceMetrics(); loadSources()
  },
}))

onUnmounted(() => {
  isUnmounted = true
  if (refreshInterval.value) clearInterval(refreshInterval.value)
  stopJobPolling()
})
</script>
<style scoped>
/* Issue #704: Uses CSS design tokens via getCssVar() helper */
.codebase-analytics {
  padding: clamp(var(--spacing-3), 2.6vw, var(--spacing-5));
  background: var(--bg-primary);
  color: var(--text-primary);
  /* #10750 C2: fill scrolling parent; drop inner overflow to avoid double scroll */
  min-height: 100%;
  overflow-x: hidden;
  /* One card radius on this screen, the mockup's, for its own cards and the kit's (#24015) */
  --radius-lg: var(--card-radius);
  --radius-xl: var(--card-radius);
  --aui-radius-lg: var(--card-radius);
}

.empty-state-container {
  padding: var(--spacing-8) var(--spacing-4);
  display: flex;
  justify-content: center;
}

/* Traditional Analytics Section */
.analytics-section {
  margin-top: var(--spacing-6);
  padding: var(--spacing-5);
  background: var(--bg-secondary);
  border-radius: var(--radius-xl);
  border: 1px solid var(--bg-tertiary);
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
  width: var(--spacing-10);
  height: var(--spacing-5);
  background: var(--bg-tertiary);
  border-radius: var(--radius-xl);
  position: relative;
  transition: all var(--duration-300);
}

.toggle-slider:before {
  content: '';
  width: var(--spacing-4);
  height: var(--spacing-4);
  background: var(--text-on-primary);
  border-radius: 50%;
  position: absolute;
  top: var(--spacing-0-5);
  left: var(--spacing-0-5);
  transition: all var(--duration-300);
}

.toggle-switch input:checked + .toggle-slider {
  background: var(--chart-green);
}

.toggle-switch input:checked + .toggle-slider:before {
  transform: translateX(var(--spacing-5));
}

.real-time-controls [data-slot='button'] {
  min-height: var(--btn-height-sm);
}

/* Issue #3436: Per-project sub-tab bar */
.project-sub-tabs-container {
  margin-top: var(--spacing-6);
  border-top: 1px solid var(--border-default);
}

.project-sub-tabs {
  display: flex;
  gap: var(--spacing-0-5);
  padding: var(--spacing-0) var(--spacing-0) var(--spacing-0) var(--spacing-0);
  overflow-x: auto;
  border-bottom: 1px solid var(--border-default);
  background-color: var(--bg-secondary);
}

.project-sub-tab {
  display: flex;
  align-items: center;
  gap: var(--spacing-1-5);
  padding: var(--spacing-2-5) var(--spacing-4);
  font-size: var(--text-sm);
  font-weight: 500;
  color: var(--text-secondary);
  text-decoration: none;
  border-bottom: 2px solid transparent;
  transition: all var(--duration-150) var(--ease-in-out);
  position: relative;
  top: var(--spacing-px);
  white-space: nowrap;
}

.project-sub-tab:hover {
  color: var(--text-primary);
  background-color: var(--bg-tertiary);
}

.project-sub-tab-active {
  color: var(--text-primary);
  border-bottom-color: var(--color-primary);
  background-color: transparent;
}

.project-sub-tab-active:hover {
  color: var(--text-primary);
  background-color: var(--bg-tertiary);
}

.sub-tab-icon {
  width: var(--spacing-4);
  height: var(--spacing-4);
  flex-shrink: 0;
}

.project-sub-tab-view {
  margin-top: var(--spacing-4);
}
</style>
