<template>
  <div v-if="vectorStats" class="vector-chart-section">
    <h4><Icon name="chart-pie" /> {{ $t('knowledge.stats.vectorDistribution') }}</h4>
    <BaseAlert v-if="counts === 'unread'" variant="warning">{{ $t('knowledge.stats.figuresUnread') }}</BaseAlert>
    <p v-else-if="counts === 'pending'" role="status">{{ $t('common.loading') }}</p>
    <div v-else class="vector-categories-chart">
      <div
        v-for="(category, idx) in vectorStats.categories"
        :key="idx"
        class="category-bar"
      >
        <div class="category-info">
          <span class="category-name">{{ formatCategoryName(category) }}</span>
          <span class="category-count">{{ $t('knowledge.stats.factsCount', { count: getCategoryFactCount(category) }) }}</span>
        </div>
        <div class="category-progress">
          <div
            class="category-fill"
            :style="{
              width: getCategoryPercentage(category) + '%',
              backgroundColor: getCategoryColor(idx)
            }"
          ></div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss
/**
 * Vector Stats Section Component
 *
 * Displays vector category distribution chart for KnowledgeHealthAnalytics.
 * Self-contained: owns useVectorStats and useKnowledgeStats composables.
 * Wired into KnowledgeHealthAnalytics.vue (#11562).
 *
 * Issue #184: Split oversized Vue components
 * Issue #11562: Wire in orphaned stats subpanels
 */

import { onMounted, ref } from 'vue'
import { BaseAlert, ownValue } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { useVectorStats } from '@/composables/knowledge/useVectorStats'
import { useKnowledgeStats } from '@/composables/knowledge/useKnowledgeStats'
import { formatCategoryName } from '@/utils/formatHelpers'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('VectorStatsSection')

const { vectorStats } = useVectorStats()
// useKnowledgeStats is a shared-singleton (#11658): every call returns the
// same module-level refs, so this section fetches its own category facts and
// any other consumer observes the same `categoryFactCounts`.
const { categoryFactCounts, refreshCategoryFacts } = useKnowledgeStats()

const counts = ref<'pending' | 'read' | 'unread'>('pending')

onMounted(async () => {
  const result = await refreshCategoryFacts()
  counts.value = result === null ? 'unread' : 'read'
  if (result === null) {
    logger.warn('Failed to fetch category facts; distribution chart is not shown')
  }
})

const getCategoryFactCount = (category: string): number => {
  return ownValue(categoryFactCounts.value, category, 0)
}

const getCategoryPercentage = (category: string): number => {
  const total = vectorStats.value?.total_facts || 1
  const count = getCategoryFactCount(category)
  return Math.round((count / total) * 100)
}

const getCategoryColor = (index: number): string => {
  const colors = [
    'var(--color-primary)',
    'var(--color-success)',
    'var(--color-warning)',
    'var(--chart-purple)',
    'var(--color-error)',
    'var(--chart-cyan)'
  ]
  return colors[index % colors.length]
}
</script>

<style scoped>
/* Issue #704: Migrated to CSS design tokens */
.vector-chart-section {
  background: var(--bg-secondary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xl);
  padding: var(--spacing-6);
}

.vector-chart-section h4 {
  color: var(--text-primary);
  font-size: var(--text-lg);
  font-weight: var(--font-semibold);
  margin-bottom: var(--spacing-6);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.vector-categories-chart {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
}

.category-bar {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
}

.category-info {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: var(--text-sm);
}

.category-name {
  color: var(--text-primary);
  font-weight: var(--font-medium);
}

.category-count {
  color: var(--text-secondary);
  font-size: var(--text-xs);
}

.category-progress {
  height: 1.5rem;
  background: var(--bg-primary);
  border-radius: var(--radius-xl);
  overflow: hidden;
  position: relative;
}

.category-fill {
  height: 100%;
  border-radius: var(--radius-xl);
  transition: width var(--duration-500) var(--ease-out);
}
</style>
