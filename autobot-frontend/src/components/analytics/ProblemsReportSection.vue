<template>
  <div class="problems-section analytics-section plain-section">
    <h3>
      <Icon name="exclamation-triangle" /> {{ $t('analytics.problems.title') }}
      <span v-if="problems && problems.length > 0" class="total-count">
        ({{ problems.length.toLocaleString() }} {{ $t('analytics.problems.total') }})
      </span>
      <!-- Issue #609: Section Export Buttons -->
      <div class="section-export-buttons">
        <button
          @click="emit('export', 'md')"
          class="export-btn"
          :disabled="!problems || problems.length === 0"
          :title="$t('analytics.problems.exportMarkdown')"
        >
          <Icon name="file-alt" /> MD
        </button>
        <button
          @click="emit('export', 'json')"
          class="export-btn"
          :disabled="!problems || problems.length === 0"
          :title="$t('analytics.problems.exportJson')"
        >
          <Icon name="file-code" /> JSON
        </button>
      </div>
    </h3>
    <EmptyState
      v-if="error"
      icon="exclamation-triangle"
      :message="$t('analytics.codebase.sectionLoadFailed', { error })"
    />
    <div v-else-if="problems && problems.length > 0" class="section-content">
      <!-- Severity Summary Cards -->
      <div class="summary-cards">
        <div class="summary-card total">
          <div class="summary-value">{{ problems.length.toLocaleString() }}</div>
          <div class="summary-label">{{ $t('analytics.problems.total') }}</div>
        </div>
        <div
          v-for="(problemList, severity) in problemsBySeverity"
          :key="severity"
          class="summary-card"
          :class="severity"
        >
          <div class="summary-value">{{ problemList.length.toLocaleString() }}</div>
          <div class="summary-label">{{ capitalize(severity) }}</div>
        </div>
      </div>

      <!-- Grouped by Type (Accordion) -->
      <div class="accordion-groups">
        <div
          v-for="(typeData, type) in problemsByType"
          :key="type"
          class="accordion-group"
        >
          <div
            class="accordion-header"
            @click="toggleProblemType(String(type))"
          >
            <div class="header-info">
              <Icon :name="isTypeExpanded(type) ? 'chevron-down' : 'chevron-right'" />
              <span class="header-name">{{ formatProblemType(String(type)) }}</span>
              <span class="header-count">({{ typeData.problems.length.toLocaleString() }})</span>
            </div>
            <div class="header-badges">
              <span v-if="typeData.severityCounts.critical" class="severity-badge critical">
                {{ typeData.severityCounts.critical }} {{ $t('analytics.problems.critical') }}
              </span>
              <span v-if="typeData.severityCounts.high" class="severity-badge high">
                {{ typeData.severityCounts.high }} {{ $t('analytics.problems.high') }}
              </span>
              <span v-if="typeData.severityCounts.medium" class="severity-badge medium">
                {{ typeData.severityCounts.medium }} {{ $t('analytics.problems.medium') }}
              </span>
              <span v-if="typeData.severityCounts.low" class="severity-badge low">
                {{ typeData.severityCounts.low }} {{ $t('analytics.problems.low') }}
              </span>
            </div>
          </div>
          <transition name="accordion">
            <div v-if="isTypeExpanded(type)" class="accordion-items">
              <div
                v-for="(problem, index) in visible(type, typeData.problems)"
                :key="index"
                class="list-item"
                :class="getItemSeverityClass(problem.severity)"
              >
                <div class="item-header">
                  <span class="item-severity" :class="problem.severity?.toLowerCase()">
                    {{ problem.severity || $t('analytics.codebase.shared.unknown') }}
                  </span>
                </div>
                <div class="item-description">{{ problem.description || problem.message }}</div>
                <div class="item-location">{{ problem.file_path }}{{ problem.line_number ? ':' + problem.line_number : '' }}</div>
                <div v-if="problem.suggestion" class="item-suggestion">{{ problem.suggestion }}</div>
              </div>
              <TruncationNotice :shown="shown(type, typeData.problems.length)" :total="typeData.problems.length" :step="20" @show-more="showMore(type)" />
            </div>
          </transition>
        </div>
      </div>
    </div>
    <EmptyState
      v-else
      icon="check-circle"
      :message="$t('analytics.problems.emptyMessage')"
      variant="success"
    />
  </div>
</template>

<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss
/**
 * Problems Report Section Component
 *
 * Displays code problems grouped by type and severity.
 * Extracted from CodebaseAnalytics.vue for better maintainability.
 *
 * Issue #184: Split oversized Vue components
 */

import Icon from '@/components/ui/Icon.vue'
import { useShowMore, ownValue } from '@autobot/ui'
import TruncationNotice from './TruncationNotice.vue'
import { useGroupingMemo } from '@/composables/useComputedMemo'
import { useExpansion } from '@/composables/useExpansion'
import EmptyState from '@/components/ui/EmptyState.vue'

interface Problem {
  severity: string
  description?: string
  message?: string
  file_path: string
  line?: number
  line_number?: number
  suggestion?: string
  type?: string
  problem_type?: string
  category?: string
}

interface Props {
  problems: Problem[]
  /** A failed load is not "no problems detected" -- show it as a failure. */
  error?: string
}

const props = defineProps<Props>()

// #12741: a capped list is expandable; the notice below it is the control.
const PAGE_SIZE = 20
const { visible, shown, showMore } = useShowMore(PAGE_SIZE, () => props.problems)
const emit = defineEmits<{
  export: [format: string]
}>()

const typeExpansion = useExpansion<string>()
const isTypeExpanded = typeExpansion.isExpanded

// Issue #4036: Memoized grouping - avoid recalculating on every render
const problemsBySeverity = useGroupingMemo(
  () => {
    const groups: Record<string, Problem[]> = {
      critical: [],
      high: [],
      medium: [],
      low: []
    }
    props.problems.forEach(p => {
      const sev = (p.severity || 'low').toLowerCase()
      ownValue(groups, sev, null)?.push(p)
    })
    return groups
  },
  () => [props.problems],
  { ttl: 60000 } // 1 minute TTL for severity grouping
)

// Issue #4036: Memoized complex grouping with severity counts
const problemsByType = useGroupingMemo(
  () => {
    const groups: Record<string, { problems: Problem[], severityCounts: Record<string, number> }> = Object.create(null)
    props.problems.forEach(p => {
      const type = p.problem_type || p.type || 'unknown'
      if (!groups[type]) {
        groups[type] = { problems: [], severityCounts: { critical: 0, high: 0, medium: 0, low: 0 } }
      }
      groups[type].problems.push(p)
      const sev = (p.severity || 'low').toLowerCase()
      if (ownValue(groups[type].severityCounts, sev, null) !== null) {
        groups[type].severityCounts[sev]++
      }
    })
    return groups
  },
  () => [props.problems],
  { ttl: 120000 } // 2 minutes TTL for type grouping (more complex)
)

const toggleProblemType = (type: string) => {
  typeExpansion.toggle(type)
}

const formatProblemType = (type: string): string => {
  return type.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
}

const capitalize = (str: string): string => {
  return str.charAt(0).toUpperCase() + str.slice(1)
}

const getItemSeverityClass = (severity: string): string => {
  return `item-${(severity || 'low').toLowerCase()}`
}
</script>

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>

<style scoped>
/** Issue #704: Migrated to design tokens */

</style>
