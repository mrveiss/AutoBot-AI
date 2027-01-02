<template>
  <div class="declarations-section analytics-section plain-section">
    <AnalyticsSectionHeader
      icon="code"
      :title="$t('analytics.declarations.title')"
      :count="total ? `(${total.toLocaleString()} ${$t('analytics.declarations.total')})` : ''"
      :state="pages.exporting.value ? $t('analytics.declarations.exporting') : ''"
      :loading="loading"
      :completed-at="indexRunTime(pages.totals.value)"
      :export-reason="exportReason"
      @refresh="emit('refresh')"
      @export="(fmt) => emit('export', fmt)"
    />
    <SectionStatus v-if="busy || error" :loading="busy" :error="error" :has-content="total > 0" @retry="pages.retry()" />
    <SectionStatus
      v-if="pages.changing.value"
      :error="$t('analytics.declarations.listChanging')" :has-content="total > 0" verbatim @retry="pages.retry()"
    />
    <div v-if="total > 0" class="section-content">
      <!-- Type Summary Cards -->
      <div class="summary-cards">
        <div class="summary-card total">
          <div class="summary-value">{{ total.toLocaleString() }}</div>
          <div class="summary-label">{{ $t('analytics.declarations.total') }}</div>
        </div>
        <div v-for="type in types" :key="type" class="summary-card">
          <div class="summary-value">{{ pages.countOf(type).toLocaleString() }}</div>
          <div class="summary-label">{{ formatDeclarationType(type) }}</div>
        </div>
      </div>

      <!-- Grouped by Type (Accordion) -->
      <div class="accordion-groups">
        <div v-for="type in types" :key="type" class="accordion-group">
          <div class="accordion-header" @click="pages.toggle(type)">
            <div class="header-info">
              <i :class="pages.groups[type].open ? 'fas fa-chevron-down' : 'fas fa-chevron-right'"></i>
              <span class="header-name">{{ formatDeclarationType(type) }}</span>
              <span class="header-count">({{ pages.countOf(type).toLocaleString() }})</span>
            </div>
            <div class="header-badges">
              <span v-if="exportedCount(type) > 0" class="export-badge">
                {{ exportedCount(type) }} {{ $t('analytics.declarations.exported') }}
              </span>
            </div>
          </div>
          <transition name="accordion">
            <div v-if="pages.groups[type].open" class="accordion-items">
              <SectionStatus v-if="pages.groups[type].loading && !pages.groups[type].rows.length" loading />
              <div
                v-for="(declaration, index) in visible(type)"
                :key="index"
                class="list-item"
                :class="{ 'item-exported': declaration.is_exported }"
              >
                <div class="item-header">
                  <span class="item-name">{{ declaration.name }}</span>
                  <span v-if="declaration.is_exported" class="export-badge small">{{ $t('analytics.declarations.exported') }}</span>
                </div>
                <div class="item-location">{{ declaration.file_path }}:{{ declaration.line_number }}</div>
              </div>
              <TruncationNotice
                v-if="pages.groups[type].rows.length"
                :shown="visible(type).length" :total="pages.countOf(type)" :step="DECLARATION_PAGE"
                @show-more="pages.showMore(type)"
              />
            </div>
          </transition>
        </div>
      </div>
    </div>
    <EmptyState
      v-else-if="!busy && !error && !pages.changing.value"
      icon="code"
      :message="$t('analytics.declarations.emptyMessage')"
    />
  </div>
</template>

<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss
/**
 * Declarations Section Component
 *
 * Displays code declarations grouped by type.
 * Extracted from CodebaseAnalytics.vue for better maintainability.
 *
 * Issue #184: Split oversized Vue components
 * Issue #704: Migrated to design tokens
 */

import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import TruncationNotice from './TruncationNotice.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import AnalyticsSectionHeader from '@/components/analytics/AnalyticsSectionHeader.vue'
import { indexRunTime } from '@/composables/analytics/resultTimes'
import SectionStatus from '@/components/analytics/SectionStatus.vue'
import { toDeclarationPanelRows } from '@/composables/analytics/declarationPanelRows'
import {
  DECLARATION_PAGE,
  DECLARATION_TYPES,
  type DeclarationPages,
  type DeclarationType,
} from '@/composables/analytics/useDeclarationPages'

const { t } = useI18n()

interface Props {
  /** The paged declarations of the chosen source; this component only shows them. */
  pages: DeclarationPages
  /** #5368: render a spinner during the scan instead of empty-state. */
  loading?: boolean
  /** A failed load is not "no declarations found" -- show it as a failure. */
  error?: string
}

const props = defineProps<Props>()
const emit = defineEmits<{
  export: [format: 'md' | 'json']
  refresh: []
}>()

const total = computed(() => props.pages.totals.value?.total || 0)
const busy = computed(() => props.loading || DECLARATION_TYPES.some((type) => props.pages.groups[type].loading))
const types = computed(() => DECLARATION_TYPES.filter((type) => props.pages.countOf(type) > 0))
const exportReason = computed(() => {
  if (props.pages.exporting.value) return t('analytics.declarations.exporting')
  return total.value ? '' : t('analytics.codebase.sectionHeader.nothingToExport')
})

const visible = (type: DeclarationType) => {
  const group = props.pages.groups[type]
  return toDeclarationPanelRows(group.rows.slice(0, group.shown))
}

// A count over a part of a type is not the type's count, so it is said only for a whole one.
const exportedCount = (type: DeclarationType): number => {
  const group = props.pages.groups[type]
  const whole = group.loaded && group.nextOffset === null
  return whole ? group.rows.filter((row) => row.is_exported).length : 0
}

const formatDeclarationType = (type: string): string => {
  const key = `analytics.declarations.types.${type}`
  const translated = t(key)
  // Fall back to capitalized type name if key not found
  return translated !== key ? translated : type.charAt(0).toUpperCase() + type.slice(1)
}
</script>

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>

<style scoped>

.export-badge {
  padding: var(--spacing-0-5) var(--spacing-2);
  border-radius: var(--radius-default);
  font-size: var(--text-xs);
  font-weight: var(--font-semibold);
  background: var(--info-bg);
  color: var(--info-fg);
}

.export-badge.small {
  font-size: var(--text-xs);
  padding: var(--spacing-px) var(--spacing-1-5);
}

.list-item.item-exported {
  border-left-color: var(--color-info);
}
</style>
