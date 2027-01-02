<template>
  <div class="declarations-section analytics-section plain-section">
    <AnalyticsSectionHeader
      icon="code"
      :title="$t('analytics.declarations.title')"
      :count="declarations?.length ? `(${declarations.length.toLocaleString()} ${$t('analytics.declarations.total')})` : ''"
      :loading="loading"
      :export-reason="declarations?.length ? '' : $t('analytics.codebase.sectionHeader.nothingToExport')"
      @refresh="emit('refresh')"
      @export="(fmt) => emit('export', fmt)"
    />
    <div v-if="loading" class="section-loading">
      <Icon name="spinner" :spin="true" />
      <span>{{ $t('analytics.codebase.actions.loading') }}</span>
    </div>
    <EmptyState
      v-else-if="error"
      icon="exclamation-triangle"
      :message="$t('analytics.codebase.sectionLoadFailed', { error })"
    >
      <template #actions>
        <BaseButton variant="link" size="sm" @click="emit('refresh')">{{ $t('analytics.codebase.actions.retry') }}</BaseButton>
      </template>
    </EmptyState>
    <div v-else-if="declarations && declarations.length > 0" class="section-content">
      <!-- Type Summary Cards -->
      <div class="summary-cards">
        <div class="summary-card total">
          <div class="summary-value">{{ declarations.length.toLocaleString() }}</div>
          <div class="summary-label">{{ $t('analytics.declarations.total') }}</div>
        </div>
        <div
          v-for="(typeData, type) in declarationsByType"
          :key="type"
          class="summary-card"
        >
          <div class="summary-value">{{ typeData.declarations.length.toLocaleString() }}</div>
          <div class="summary-label">{{ formatDeclarationType(String(type)) }}</div>
        </div>
      </div>

      <!-- Grouped by Type (Accordion) -->
      <div class="accordion-groups">
        <div
          v-for="(typeData, type) in declarationsByType"
          :key="type"
          class="accordion-group"
        >
          <div
            class="accordion-header"
            @click="toggleDeclarationType(String(type))"
          >
            <div class="header-info">
              <i :class="isExpandedType(type) ? 'fas fa-chevron-down' : 'fas fa-chevron-right'"></i>
              <span class="header-name">{{ formatDeclarationType(String(type)) }}</span>
              <span class="header-count">({{ typeData.declarations.length.toLocaleString() }})</span>
            </div>
            <div class="header-badges">
              <span v-if="typeData.exportedCount > 0" class="export-badge">
                {{ typeData.exportedCount }} {{ $t('analytics.declarations.exported') }}
              </span>
            </div>
          </div>
          <transition name="accordion">
            <div v-if="isExpandedType(type)" class="accordion-items">
              <div
                v-for="(declaration, index) in visible(type, typeData.declarations)"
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
              <TruncationNotice :shown="shown(type, typeData.declarations.length)" :total="typeData.declarations.length" :step="30" @show-more="showMore(type)" />
            </div>
          </transition>
        </div>
      </div>
    </div>
    <EmptyState
      v-else-if="!loading"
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

import { useI18n } from 'vue-i18n'
import { BaseButton, useShowMore } from '@autobot/ui'
import TruncationNotice from './TruncationNotice.vue'
import { useGroupingMemo } from '@/composables/useComputedMemo'
import { useExpansion } from '@/composables/useExpansion'
import EmptyState from '@/components/ui/EmptyState.vue'
import AnalyticsSectionHeader from '@/components/analytics/AnalyticsSectionHeader.vue'
import Icon from '@/components/ui/Icon.vue'

const { t } = useI18n()

interface Declaration {
  name: string
  file_path: string
  line_number: number
  is_exported: boolean
  declaration_type?: string
}

interface Props {
  declarations: Declaration[]
  /** #5368: render a spinner during the scan instead of empty-state. */
  loading?: boolean
  /** A failed load is not "no declarations found" -- show it as a failure. */
  error?: string
}

const props = defineProps<Props>()

// #12741: a capped list is expandable; the notice below it is the control.
const PAGE_SIZE = 30
const { visible, shown, showMore } = useShowMore(PAGE_SIZE, () => props.declarations)
const emit = defineEmits<{
  export: [format: 'md' | 'json']
  refresh: []
}>()

const typeExpansion = useExpansion<string>()
const isExpandedType = typeExpansion.isExpanded

// Issue #4036: Memoized type grouping with export counts
const declarationsByType = useGroupingMemo(
  () => {
    const groups: Record<string, { declarations: Declaration[], exportedCount: number }> = Object.create(null)
    props.declarations.forEach(d => {
      const type = d.declaration_type || 'unknown'
      if (!groups[type]) {
        groups[type] = { declarations: [], exportedCount: 0 }
      }
      groups[type].declarations.push(d)
      if (d.is_exported) groups[type].exportedCount++
    })
    return groups
  },
  () => [props.declarations],
  { ttl: 120000 } // 2 minutes TTL for type grouping
)

const toggleDeclarationType = (type: string) => {
  typeExpansion.toggle(type)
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

.section-loading i {
  color: var(--info-fg);
}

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
