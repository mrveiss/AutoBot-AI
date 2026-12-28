<template>
  <div class="knowledge-health-analytics">
    <!-- Error Notification -->
    <div v-if="errorMessage" class="error-notification" role="alert" aria-live="assertive">
      <Icon name="exclamation-circle" />
      <span>{{ errorMessage }}</span>
      <button @click="clearError()" class="close-btn" :aria-label="$t('knowledge.stats.closeError')">
        <Icon name="times" />
      </button>
    </div>

    <!-- In place of figures that would be 0 because nothing was read yet, or nothing could be (#22356) -->
    <p v-if="figures === 'pending'" role="status">{{ $t('common.loading') }}</p>
    <BaseAlert v-else-if="figures === 'unread'" variant="warning">
      {{ $t('knowledge.stats.figuresUnread') }}
      <template #actions>
        <BaseButton variant="secondary" size="sm" :loading="isReading" @click="refreshStats">{{ $t('common.retry') }}</BaseButton>
      </template>
    </BaseAlert>

    <!-- Vector Categories Distribution Chart -->
    <VectorStatsSection v-if="figures === 'read'" />

    <!-- Document Change Feed Section (PROMINENT) -->
    <div class="change-feed-section-wrapper">
      <div class="section-header prominent">
        <h3><Icon name="sync-alt" /> {{ $t('knowledge.stats.documentLifecycle') }}</h3>
        <span class="section-badge">{{ $t('knowledge.stats.realTimeTracking') }}</span>
      </div>
      <DocumentChangeFeed />
    </div>

    <!-- Compact Overview Row -->
    <StatsOverviewCards
      v-if="figures === 'read'"
      :document-count="documentCount"
      :category-count="store.categoryCount"
      :entries="entries"
      :unique-tags-count="uniqueTags"
      :avg-docs-per-category="avgDocsPerCategory"
      :avg-tags-per-doc="avgTagsPerDoc"
      :total-storage-size="totalStorageSize"
      :avg-doc-size="avgDocSize"
    />

    <!-- Charts Section -->
    <StatsChartsSection
      v-if="figures === 'read'"
      :top-categories="topCategories"
      :max-category-count="maxCategoryCount"
      :documents-by-type="documentsByType"
      :total-documents="documentCount"
    />

    <!-- Recent changes and tags need the entries themselves (#23995) -->
    <p v-if="entries === 'pending'" role="status">{{ $t('knowledge.entries.loadingEntries') }}</p>
    <BaseAlert v-else-if="entries === 'unread'" variant="warning">
      {{ $t('knowledge.stats.entriesUnread') }}
      <template #actions>
        <BaseButton variant="secondary" size="sm" @click="controller?.loadAllDocuments()">{{ $t('common.retry') }}</BaseButton>
      </template>
    </BaseAlert>
    <template v-else>
      <BaseAlert v-if="listStatus.stale" variant="warning">{{ $t('knowledge.stats.entriesStale') }}</BaseAlert>
      <BaseAlert v-if="listStatus.truncated" variant="warning">{{ $t('knowledge.stats.entriesTruncated') }}</BaseAlert>
      <RecentActivityPanel :activities="recentActivities" />
      <TagCloudPanel :tags="popularTags" />
    </template>

    <!-- Actions: the files hold every figure of the screen, so they wait for all of them -->
    <StatsActionsPanel
      v-if="figures === 'read' && entries === 'read'"
      @export="exportStats"
      @generate-report="generateReport"
    />
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import { ref, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useKnowledgeStore } from '@/stores/useKnowledgeStore'
import { typeLabel, useKnowledgeFigures, type ReadState } from '@/composables/knowledge/useKnowledgeFigures'
import { useKnowledgeListStatus } from '@/stores/useKnowledgeListStatus'
import type { DetailedKnowledgeStats } from '@/models/repositories/KnowledgeRepository'
import { useKnowledgeController } from '@/models/controllers/index'
import DocumentChangeFeed from '@/components/knowledge/DocumentChangeFeed.vue'
import { formatFileSize, formatISOString, isoDateStamp } from '@/utils/formatHelpers'
import { BaseAlert, BaseButton, saveTextFile } from '@autobot/ui'
import { createLogger } from '@/utils/debugUtils'
import { useTransientError } from '@/composables/useTransientError'
import {
  VectorStatsSection,
  StatsOverviewCards,
  StatsChartsSection,
  RecentActivityPanel,
  TagCloudPanel,
  StatsActionsPanel
} from '@/components/knowledge/stats'

// Import shared document feed wrapper styles
import '@/styles/document-feed-wrapper.css'

// Create scoped logger
const logger = createLogger('KnowledgeHealthAnalytics')
const { t } = useI18n()

// TypeScript Interfaces
interface Activity {
  id: string | number
  type: 'created' | 'updated'
  description: string
  timestamp: Date | string
}

interface KnowledgeController {
  refreshStats: () => Promise<void>
  getDetailedStats: () => Promise<Partial<DetailedKnowledgeStats>>
  loadAllDocuments: () => Promise<void>
}

const store = useKnowledgeStore()
const listStatus = useKnowledgeListStatus()

// Defensive controller initialization
let controller: KnowledgeController | null = null
try {
  controller = useKnowledgeController() as unknown as KnowledgeController
  logger.info('Knowledge controller initialized:', controller)
} catch (error) {
  logger.error('Failed to initialize knowledge controller:', error)
  controller = {
    refreshStats: async () => { logger.warn('Controller not available') },
    getDetailedStats: async () => ({}),
    loadAllDocuments: async () => { listStatus.failed() }
  }
}

// State
const detail = ref<Partial<DetailedKnowledgeStats> | null>(null)
const detailedStats = ref<ReadState>('pending')
const isReading = ref(false)
const figures = computed<ReadState>(() => (listStatus.categoriesDegraded ? 'unread' : detailedStats.value))
const {
  documentCount, documentsByType, typeShare, categoryShare, totalStorageSize, avgDocSize, avgDocsPerCategory, topCategories, maxCategoryCount,
  entries, uniqueTags, avgTagsPerDoc, popularTags, latestDocuments, addedThisWeek,
} = useKnowledgeFigures(() => detail.value)
const { message: errorMessage, show: showErrorNotification, clear: clearError } = useTransientError()

const recentActivities = computed<Activity[]>(() =>
  latestDocuments.value.map((doc) => {
    const type: Activity['type'] = new Date(doc.createdAt).getTime() === new Date(doc.updatedAt).getTime() ? 'created' : 'updated'
    const key = type === 'created' ? 'knowledge.health.activityCreated' : 'knowledge.health.activityUpdated'
    return { id: doc.id, type, description: t(key, { title: doc.title || t('knowledge.entries.untitled') }), timestamp: doc.updatedAt }
  }),
)

// Methods
const refreshStats = async () => {
  isReading.value = true
  try {
    if (controller && typeof controller.refreshStats === 'function') {
      await controller.refreshStats() // the figures use the counts; a failed read arrives as categoriesDegraded
    } else {
      logger.warn('Controller refreshStats method not available')
    }

    if (controller && typeof controller.getDetailedStats === 'function') {
      const answer = await controller.getDetailedStats()
      detail.value = answer
      // Only an explicit "not degraded" makes a 0 a fact; an answer without it says nothing (#22356).
      detailedStats.value = answer?.degraded !== false || answer.status === 'offline' ? 'unread' : 'read'
    } else {
      logger.warn('Controller getDetailedStats method not available')
    }
  } catch (error) {
    detailedStats.value = 'unread'
    logger.error('Failed to refresh stats:', error)
    const errorMsg = error instanceof Error ? error.message : String(error)
    showErrorNotification(`Failed to load statistics: ${errorMsg}`)
  } finally {
    isReading.value = false
  }
}

/** What the screen says about the entries, for the report. */
const entryNotes = () =>
  (listStatus.truncated ? '\n- Tags and recent documents cover only part of the entries' : '') +
  (listStatus.stale ? '\n- Tags and recent documents may be out of date' : '')

const exportStats = async () => {
  const stats = {
    overview: {
      totalDocuments: documentCount.value,
      totalCategories: store.categoryCount,
      uniqueTags: uniqueTags.value,
      totalStorageSize: totalStorageSize.value,
      averageDocumentSize: avgDocSize.value,
      averageTagsPerDocument: avgTagsPerDoc.value,
      averageDocumentsPerCategory: avgDocsPerCategory.value
    },
    categories: store.categories.map(cat => ({
      name: cat.name,
      documentCount: cat.documentCount,
      percentage: categoryShare(cat.documentCount).toFixed(1)
    })),
    documentTypes: documentsByType.value,
    popularTags: popularTags.value.map(tag => ({
      tag: tag.name,
      count: tag.count
    })),
    recentActivity: recentActivities.value,
    entriesTruncated: listStatus.truncated,
    entriesStale: listStatus.stale,
    exportDate: new Date().toISOString()
  }

  saveTextFile(JSON.stringify(stats, null, 2), `knowledge-statistics-${isoDateStamp()}.json`, 'application/json')
}

const generateReport = async () => {
  const report = `
# Knowledge Base Report
Generated: ${formatISOString(new Date())}

## Overview
- Total Documents: ${documentCount.value}
- Categories: ${store.categoryCount}
- Unique Tags: ${uniqueTags.value}
- Storage Used: ${formatFileSize(totalStorageSize.value)}

## Categories Breakdown
${store.categories.map(cat => `- ${cat.name}: ${cat.documentCount} documents`).join('\n')}

## Document Types
${Object.entries(documentsByType.value).map(([type, count]) => `- ${typeLabel(type)}: ${count} (${Math.round(typeShare(count))}%)`).join('\n')}

## Growth Statistics
- Documents added this week: ${addedThisWeek.value}
- Average documents per category: ${avgDocsPerCategory.value}
- Average tags per document: ${avgTagsPerDoc.value}${entryNotes()}

## Popular Tags
${popularTags.value.slice(0, 10).map(tag => `- ${tag.name}: ${tag.count} documents`).join('\n')}
  `.trim()

  saveTextFile(report, `knowledge-report-${isoDateStamp()}.md`, 'text/markdown')
}

// Load stats on mount. Category fact counts are fetched by VectorStatsSection;
// useKnowledgeStats is a shared-singleton (#11658) so that state is shared.
onMounted(async () => {
  void controller?.loadAllDocuments() // never rejects: a failed read is recorded in the list status
  await refreshStats()
})
</script>

<style scoped>
.knowledge-health-analytics {
  padding: var(--spacing-6);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
}

/* Error Notification */
.error-notification {
  display: flex;
  align-items: center;
  gap: var(--spacing-4);
  padding: var(--spacing-4) var(--spacing-6);
  background: var(--color-error-bg);
  border: 1px solid var(--color-error-border);
  border-left: 4px solid var(--color-error);
  border-radius: var(--radius-lg);
  color: var(--color-danger-dark);
  animation: slideIn 0.3s ease-out;
}

@keyframes slideIn {
  from {
    opacity: 0;
    transform: translateY(-10px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

.error-notification span {
  flex: 1;
  font-size: var(--text-sm);
  font-weight: var(--font-medium);
}

.error-notification .close-btn {
  background: none;
  border: none;
  padding: var(--spacing-1);
  color: var(--color-danger-dark);
  cursor: pointer;
  opacity: 0.7;
  transition: opacity var(--duration-200);
  flex-shrink: 0;
}

.error-notification .close-btn:hover {
  opacity: 1;
}
</style>
