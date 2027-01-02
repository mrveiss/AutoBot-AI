<template>
  <div class="duplicates-section analytics-section plain-section">
    <AnalyticsSectionHeader
      icon="copy"
      :title="$t('analytics.duplicates.title')"
      :count="duplicates?.length ? `(${totalCount.toLocaleString()} ${$t('analytics.duplicates.clusters')})` : ''"
      :loading="loading"
      :export-reason="duplicates?.length ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
      @refresh="emit('refresh')"
      @export="(fmt) => emit('export', fmt)"
    >
      <template #actions>
        <SectionButton class="section-scan-btn" icon="search" :label="$t('analytics.codebase.sectionHeader.newScan')" :disabled="loading" @click="emit('scan')" />
      </template>
    </AnalyticsSectionHeader>
    <SectionStatus v-if="loading || error" :loading="loading" :error="error" :has-content="!!duplicates?.length" @retry="emit('refresh')" />
    <div v-if="duplicates && duplicates.length > 0" class="section-content">
      <StaleResultNotice kind="duplicates" />
      <!-- Similarity Summary Cards -->
      <div class="summary-cards">
        <div class="summary-card total">
          <div class="summary-value">{{ totalCount.toLocaleString() }}</div>
          <div class="summary-label">{{ $t('analytics.duplicates.totalClusters') }}</div>
        </div>
        <div class="summary-card high">
          <div class="summary-value">{{ duplicatesBySimilarity.high?.length || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.duplicates.highLabel') }}</div>
        </div>
        <div class="summary-card medium">
          <div class="summary-value">{{ duplicatesBySimilarity.medium?.length || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.duplicates.mediumLabel') }}</div>
        </div>
        <div class="summary-card low">
          <div class="summary-value">{{ duplicatesBySimilarity.low?.length || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.duplicates.lowLabel') }}</div>
        </div>
        <div class="summary-card info">
          <div class="summary-value">{{ totalDuplicateLines.toLocaleString() }}</div>
          <div class="summary-label">{{ $t('analytics.duplicates.totalLines') }}</div>
        </div>
      </div>

      <!-- #22157: the true size of the scan; the rows below are only what the server returned -->
      <div v-if="summary" class="header-info">
        <span class="header-count">{{ $t('analytics.duplicates.exactClusters', { count: summary.exactCount }) }}</span>
        <span class="header-count">{{ $t('analytics.duplicates.structuralClusters', { count: summary.structuralCount }) }}</span>
        <span v-if="summary.totalLocations !== null" class="header-count">{{ $t('analytics.duplicates.totalLocations', { count: summary.totalLocations }) }}</span>
        <span v-if="summary.excludedDirs.length" class="header-count">
          {{ $t('analytics.duplicates.excluded', { dirs: summary.excludedDirs.join(', ') }) }}
        </span>
      </div>
      <TruncationNotice v-if="summary" :shown="duplicates.length" :total="summary.totalCount" server-limited />

      <!-- Duplicates by Similarity Group -->
      <div class="accordion-groups">
        <div
          v-for="(group, similarity) in duplicatesBySimilarity"
          :key="similarity"
          v-show="group && group.length > 0"
          class="accordion-group"
        >
          <div
            class="accordion-header"
            @click="toggleDuplicateGroup(String(similarity))"
          >
            <div class="header-info">
              <Icon :name="isGroupExpanded(similarity) ? 'chevron-down' : 'chevron-right'" />
              <span class="header-name">{{ formatSimilarityGroup(String(similarity)) }}</span>
              <span class="header-count">({{ group.length }})</span>
            </div>
            <div class="header-badges">
              <span class="similarity-badge" :class="similarity">
                {{ similarity === 'high' ? '90%+' : similarity === 'medium' ? '70-89%' : '<70%' }}
              </span>
            </div>
          </div>
          <transition name="accordion">
            <div v-if="isGroupExpanded(similarity)" class="accordion-items">
              <div
                v-for="(duplicate, index) in visible(similarity, group)"
                :key="index"
                class="list-item"
                :class="`item-${similarity}`"
              >
                <div class="item-header">
                  <span class="item-similarity" :class="similarity">{{ duplicate.similarity }}% {{ $t('analytics.duplicates.similar') }}</span>
                  <span v-if="duplicate.kind" class="item-lines">{{ $t(`analytics.duplicates.kind.${duplicate.kind}`) }}</span>
                  <span class="item-lines">{{ duplicate.lines }} {{ $t('analytics.duplicates.lines') }}</span>
                </div>
                <div class="item-files">
                  <div v-for="place in rowPlaces(duplicate)" :key="place" class="item-file">{{ place }}</div>
                </div>
              </div>
              <TruncationNotice :shown="shown(similarity, group.length)" :total="group.length" :step="20" @show-more="showMore(similarity)" />
            </div>
          </transition>
        </div>
      </div>
    </div>
    <!-- #17983: a failed or never-run scan is not "no duplicates found" -->
    <EmptyState
      v-else-if="!loading && !error && scanState === 'failed'"
      icon="exclamation-triangle"
      :message="$t('analytics.duplicates.scanFailed')"
    >
      <template #actions>
        <BaseButton variant="link" size="sm" @click="emit('refresh')">{{ $t('analytics.codebase.actions.retry') }}</BaseButton>
      </template>
    </EmptyState>
    <EmptyState
      v-else-if="!loading && !error && scanState === 'not_scanned'"
      icon="search"
      :message="$t('analytics.duplicates.notScanned')"
    />
    <!-- #17982: "none found" from a cached result older than the last sync says so too -->
    <template v-else-if="!loading && !error">
      <StaleResultNotice kind="duplicates" />
      <EmptyState
        icon="check-circle"
        :message="$t('analytics.duplicates.emptyMessage')"
      />
    </template>
  </div>
</template>

<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss
/**
 * Duplicates Section Component
 *
 * Displays duplicate code detection results grouped by similarity.
 * Extracted from CodebaseAnalytics.vue for better maintainability.
 *
 * Issue #184: Split oversized Vue components
 */

import Icon from '@/components/ui/Icon.vue'
import { BaseButton, useShowMore } from '@autobot/ui'
import TruncationNotice from './TruncationNotice.vue'
import StaleResultNotice from './StaleResultNotice.vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import EmptyState from '@/components/ui/EmptyState.vue'
import AnalyticsSectionHeader from '@/components/analytics/AnalyticsSectionHeader.vue'
import SectionStatus from '@/components/analytics/SectionStatus.vue'
import SectionButton from '@/components/analytics/SectionButton.vue'
import type { DuplicateScanState } from '@/composables/analytics/duplicatePayload'
import { useAggregationMemo } from '@/composables/useComputedMemo'
import { useExpansion } from '@/composables/useExpansion'
import { duplicateSummary as summary, rowPlaces } from '@/composables/analytics/duplicatePayload'
import type { DuplicateLocation } from '@/composables/analytics/analyticsTypes'

const { t } = useI18n()

interface Duplicate {
  similarity: number
  lines: number
  file1: string
  file2: string
  kind?: string
  locations?: DuplicateLocation[]
  start_line1?: number
  end_line1?: number
  start_line2?: number
  end_line2?: number
}

interface Props {
  duplicates: Duplicate[]
  /** #5368: render a spinner during the scan instead of empty-state. */
  loading?: boolean
  /** The load failed: said above the rows on hand, or in their place. */
  error?: string
  /** #17983: done | not_scanned | failed -- only "done" may show "none found". */
  scanState?: DuplicateScanState
}

const props = defineProps<Props>()

// #22157: the count is the scan's true total; `duplicates.length` is only the rows returned.
const totalCount = computed(() => summary.value?.totalCount ?? props.duplicates.length)

// #12741: a capped list is expandable; the notice below it is the control.
const PAGE_SIZE = 20
const { visible, shown, showMore } = useShowMore(PAGE_SIZE, () => props.duplicates)
const emit = defineEmits<{
  export: [format: 'md' | 'json']
  refresh: []
  scan: []
}>()

const groupExpansion = useExpansion<string>()
const isGroupExpanded = groupExpansion.isExpanded

const duplicatesBySimilarity = computed(() => {
  const groups: Record<string, Duplicate[]> = { high: [], medium: [], low: [] }
  props.duplicates.forEach(d => {
    if (d.similarity >= 90) groups.high.push(d)
    else if (d.similarity >= 70) groups.medium.push(d)
    else groups.low.push(d)
  })
  return groups
})

// Issue #4036: Memoized line count aggregation
const totalDuplicateLines = useAggregationMemo(
  () => props.duplicates.reduce((sum, d) => sum + d.lines, 0),
  () => [props.duplicates],
  { ttl: 60000 } // 1 minute TTL for line counts
)

const toggleDuplicateGroup = (similarity: string) => {
  groupExpansion.toggle(similarity)
}

const formatSimilarityGroup = (similarity: string): string => {
  const key = `analytics.duplicates.similarityGroups.${similarity}`
  const translated = t(key)
  return translated !== key ? translated : similarity
}
</script>

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>

<style scoped>
/** Issue #704: Migrated to design tokens */

.section-loading .icon {
  color: var(--info-fg);
}
</style>
