<template>
  <div class="code-smells-section analytics-section plain-section">
    <AnalyticsSectionHeader
      icon="bug"
      :title="$t('analytics.codeSmells.title')"
      :count="hasRows ? `(${smells.length.toLocaleString()} ${$t('analytics.codeSmells.found')})` : ''"
      :loading="loading || running"
      :completed-at="latestRun ? undefined : indexTime"
      :export-reason="loading ? $t('analytics.codebase.sectionHeader.stillLoading') : hasRows ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
      @refresh="emit('refresh')"
      @export="(fmt) => emit('export', fmt)"
    >
      <template #badge>
        <span v-if="codeHealthScore" class="health-badge" :class="getHealthGradeClass(codeHealthScore.grade)">
          {{ codeHealthScore.grade }} ({{ codeHealthScore.health_score }}/100)
        </span>
      </template>
      <!-- #21784: the controls sit beside the heading, so they do not join its accessible name. -->
      <template #actions>
        <BaseSelectMenu
          :model-value="category"
          :options="categoryOptions"
          :label="$t('analytics.codeSmells.category.label')"
          size="sm"
          @update:model-value="(v: string) => emit('update:category', v as SmellCategory)"
        />
        <BaseSpinner v-if="loading" size="sm" :label="$t('analytics.codeSmells.loading')" />
      </template>
    </AnalyticsSectionHeader>
    <SectionStatus v-if="runError || running" :loading="running" :error="runError" :has-content="latestRun" @retry="emit('run')" />
    <SectionStatus v-if="healthError" :error="healthError" has-content @retry="emit('retry-health')" />
    <div v-if="latestRun" class="section-content" data-testid="smells-latest-run">
      <h4>{{ $t('analytics.codebase.smells.latestRun') }} ({{ runFindings.length.toLocaleString() }})</h4>
      <div v-for="(smell, idx) in visible('latest-run', runFindings)" :key="idx" class="list-item" :class="getItemSeverityClass(smell.severity)">
        <div class="item-header">
          <span class="item-severity" :class="smell.severity?.toLowerCase()">{{ smell.severity }}</span>
          <span class="item-name">{{ formatCodeSmellType(smell.smell_type ?? '') }}</span>
        </div>
        <div class="item-description">{{ smell.description }}</div>
        <div class="item-location">{{ smell.file_path }}{{ smell.line_number ? ':' + smell.line_number : '' }}</div>
        <div v-if="smell.suggestion" class="item-suggestion">{{ smell.suggestion }}</div>
      </div>
      <TruncationNotice :shown="shown('latest-run', runFindings.length)" :total="runFindings.length" :step="20" @show-more="showMore('latest-run')" />
    </div>
    <SectionStatus v-if="error" :error="error" :has-content="hasRows" @retry="emit('refresh')" />
    <div v-if="hasRows" class="section-content">
      <p v-if="latestRun && indexTime" role="status" data-testid="smells-index-time">{{ $t('analytics.codebase.lastResult.resultOf', { time: formatTime(indexTime) }) }}</p>
      <!-- Summary Cards by Severity -->
      <div class="summary-cards">
        <div class="summary-card total">
          <div class="summary-value">{{ summary.total.toLocaleString() }}</div>
          <div class="summary-label">{{ $t('analytics.codeSmells.total') }}</div>
        </div>
        <div class="summary-card critical">
          <div class="summary-value">{{ summary.bySeverity.critical }}</div>
          <div class="summary-label">{{ $t('analytics.codeSmells.critical') }}</div>
        </div>
        <div class="summary-card high">
          <div class="summary-value">{{ summary.bySeverity.high }}</div>
          <div class="summary-label">{{ $t('analytics.codeSmells.high') }}</div>
        </div>
        <div class="summary-card medium">
          <div class="summary-value">{{ summary.bySeverity.medium }}</div>
          <div class="summary-label">{{ $t('analytics.codeSmells.medium') }}</div>
        </div>
        <div class="summary-card low">
          <div class="summary-value">{{ summary.bySeverity.low }}</div>
          <div class="summary-label">{{ $t('analytics.codeSmells.low') }}</div>
        </div>
      </div>

      <!-- Code Smells by Type (Accordion) -->
      <div class="accordion-groups">
        <div
          v-for="(group, smellType) in smellsByType"
          :key="smellType"
          class="accordion-group"
        >
          <div
            class="accordion-header"
            @click="toggleCodeSmellType(String(smellType))"
          >
            <div class="header-info">
              <Icon :name="isSmellTypeExpanded(smellType) ? 'chevron-down' : 'chevron-right'" />
              <span class="header-name">{{ formatCodeSmellType(String(smellType)) }}</span>
              <span class="header-count">({{ group.smells.length.toLocaleString() }})</span>
            </div>
            <div class="header-badges">
              <span v-if="group.severityCounts.critical > 0" class="severity-badge critical">
                {{ group.severityCounts.critical }} {{ $t('analytics.codeSmells.critical') }}
              </span>
              <span v-if="group.severityCounts.high > 0" class="severity-badge high">
                {{ group.severityCounts.high }} {{ $t('analytics.codeSmells.high') }}
              </span>
              <span v-if="group.severityCounts.medium > 0" class="severity-badge medium">
                {{ group.severityCounts.medium }} {{ $t('analytics.codeSmells.medium') }}
              </span>
              <span v-if="group.severityCounts.low > 0" class="severity-badge low">
                {{ group.severityCounts.low }} {{ $t('analytics.codeSmells.low') }}
              </span>
            </div>
          </div>

          <!-- Expanded smell items -->
          <transition name="accordion">
            <div v-if="isSmellTypeExpanded(smellType)" class="accordion-items">
              <div
                v-for="(smell, idx) in visible(smellType, group.smells)"
                :key="idx"
                class="list-item"
                :class="getItemSeverityClass(smell.severity)"
              >
                <div class="item-header">
                  <span class="item-severity" :class="smell.severity?.toLowerCase()">
                    {{ smell.severity || $t('analytics.codebase.shared.unknown') }}
                  </span>
                </div>
                <div class="item-description">{{ smell.description }}</div>
                <div class="item-location">
                  {{ smell.file_path }}{{ smell.line_number ? ':' + smell.line_number : '' }}
                </div>
                <div v-if="smell.suggestion" class="item-suggestion">{{ smell.suggestion }}</div>
              </div>
              <TruncationNotice :shown="shown(smellType, group.smells.length)" :total="group.smells.length" :step="20" @show-more="showMore(smellType)" />
            </div>
          </transition>
        </div>
      </div>
    </div>
    <EmptyState
      v-else-if="!loading && !error"
      icon="sparkles"
      :message="$t('analytics.codeSmells.emptyMessage')"
    />
  </div>
</template>

<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss
/**
 * Code Smells Section Component
 *
 * Displays code smells and anti-patterns grouped by type.
 * Extracted from CodebaseAnalytics.vue for better maintainability.
 *
 * Issue #184: Split oversized Vue components
 */

import Icon from '@/components/ui/Icon.vue'
import { BaseSelectMenu, BaseSpinner, useShowMore, ownValue } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import TruncationNotice from './TruncationNotice.vue'
import { computed } from 'vue'
import { summarizeSmells } from '@/composables/analytics/codeSmellSummary'
import { SMELL_CATEGORIES, type SmellCategory } from '@/composables/analytics/useCodeSmellProblems'
import { useGroupingMemo } from '@/composables/useComputedMemo'
import { useExpansion } from '@/composables/useExpansion'
import EmptyState from '@/components/ui/EmptyState.vue'
import AnalyticsSectionHeader from '@/components/analytics/AnalyticsSectionHeader.vue'
import { indexRunTime } from '@/composables/analytics/resultTimes'
import { createDateFormatter } from '@/utils/formatHelpers'
import SectionStatus from '@/components/analytics/SectionStatus.vue'

interface CodeSmell {
  severity: string
  description: string
  file_path: string
  line_number?: number
  suggestion?: string
  smell_type?: string
}

interface CodeHealthScore {
  grade: string
  health_score: number
}

interface Props {
  smells: CodeSmell[]
  codeHealthScore: CodeHealthScore | null
  /** The smells are derived from the problems load; its failure is not "no smells". */
  error?: string
  /** Which file category the list holds: production code, test files, or all. */
  category?: SmellCategory
  loading?: boolean
  /** The rows on hand are another category's (a load for the selected one is in flight): show none (#21784). */
  stale?: boolean
  /** A run started from the page header has answered; `runFindings` are its rows. */
  latestRun?: boolean
  runFindings?: CodeSmell[]
  runError?: string
  /** The health score read failed; its Retry reads the score, not the smells. */
  healthError?: string
  running?: boolean
}

const props = withDefaults(defineProps<Props>(), { runFindings: () => [], error: '', runError: '', healthError: '', category: undefined })
const { t } = useI18n()
/** Rows of the selected category only: a previous category's rows are not shown, nor exported, while the next loads. */
const hasRows = computed(() => props.smells.length > 0 && !props.stale)
// #20491: the index run's time. While `latestRun` lists another analysis under the header, it sits on the index rows.
const indexTime = computed(() => (props.stale ? undefined : indexRunTime(props.smells)))
const formatTime = createDateFormatter({ intl: { dateStyle: 'medium', timeStyle: 'short' } })
const categoryOptions = computed(() =>
  SMELL_CATEGORIES.map((c) => ({ value: c, label: t(`analytics.codeSmells.category.${c}`) })),
)

// #12741: a capped list is expandable; the notice below it is the control.
const PAGE_SIZE = 20
const { visible, shown, showMore } = useShowMore(PAGE_SIZE, () => props.smells)
const emit = defineEmits<{
  export: [format: 'md' | 'json']
  refresh: []
  run: []
  'retry-health': []
  'update:category': [category: SmellCategory]
}>()

const smellTypeExpansion = useExpansion<string>()
const isSmellTypeExpanded = smellTypeExpansion.isExpanded

// #20493: the cards and the export count with this one function.
const summary = computed(() => summarizeSmells(props.smells))

// Issue #4036: Memoized type grouping with severity counts
const smellsByType = useGroupingMemo(
  () => {
    const groups: Record<string, { smells: CodeSmell[], severityCounts: Record<string, number> }> = Object.create(null)
    props.smells.forEach(s => {
      const type = s.smell_type || 'unknown'
      const group = ownValue(groups, type, { smells: [], severityCounts: summary.value.byType[type] })
      group.smells.push(s)
      groups[type] = group
    })
    return groups
  },
  () => [props.smells],
  { ttl: 120000 } // 2 minutes TTL for type grouping
)

const toggleCodeSmellType = (type: string) => {
  smellTypeExpansion.toggle(type)
}

const formatCodeSmellType = (type: string): string => {
  return type.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
}

const getHealthGradeClass = (grade: string): string => {
  if (!grade) return ''
  const g = grade.toUpperCase()
  if (g === 'A' || g === 'A+') return 'grade-a'
  if (g === 'B') return 'grade-b'
  if (g === 'C') return 'grade-c'
  if (g === 'D') return 'grade-d'
  if (g === 'F') return 'grade-f'
  return 'grade-unknown'
}

const getItemSeverityClass = (severity: string): string => {
  return `item-${(severity || 'low').toLowerCase()}`
}
</script>

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>

<style scoped>
/* Issue #704: Migrated to CSS design tokens */

.health-badge {
  padding: var(--spacing-1) var(--spacing-3);
  border-radius: var(--radius-md);
  font-size: var(--text-xs);
  font-weight: var(--font-bold);
}

.grade-a { background: var(--ok-bg); color: var(--ok-fg); }
.grade-b { background: var(--info-bg); color: var(--info-fg); }
.grade-c { background: var(--warn-bg); color: var(--warn-fg); }
.grade-d { background: var(--warn-bg); color: var(--warn-fg); }
.grade-f { background: var(--bad-bg); color: var(--bad-fg); }
.grade-unknown { background: var(--idle-bg); color: var(--idle-fg); }

</style>
