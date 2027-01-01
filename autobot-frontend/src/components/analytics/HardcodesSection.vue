<template>
  <div class="hardcodes-section analytics-section plain-section">
    <h3>
      <Icon name="bolt" /> {{ $t('analytics.hardcodes.title') }}
      <span v-if="hardcodes && hardcodes.length > 0" class="total-count">
        ({{ hardcodes.length.toLocaleString() }} {{ $t('analytics.hardcodes.values') }})
      </span>
      <div v-if="hardcodes && hardcodes.length > 0" class="section-export-buttons">
        <button @click="emit('export', 'md')" class="export-btn" :title="$t('analytics.codebase.actions.exportMarkdown')">
          <Icon name="file-alt" /> MD
        </button>
        <button @click="emit('export', 'json')" class="export-btn" :title="$t('analytics.codebase.actions.exportJson')">
          <Icon name="file-code" /> JSON
        </button>
      </div>
    </h3>
    <div v-if="loading" class="section-loading">
      <Icon name="spinner" :spin="true" />
      <span>{{ $t('analytics.codebase.actions.loading') }}</span>
    </div>
    <IconEmptyState
      v-else-if="error"
      icon="exclamation-triangle"
      :message="$t('analytics.codebase.sectionLoadFailed', { error })"
    />
    <div v-else-if="hardcodes && hardcodes.length > 0" class="section-content">
      <!-- Summary Cards -->
      <div class="summary-cards">
        <div class="summary-card total">
          <div class="summary-value">{{ hardcodes.length.toLocaleString() }}</div>
          <div class="summary-label">{{ $t('analytics.hardcodes.totalValues') }}</div>
        </div>
        <div class="summary-card high">
          <div class="summary-value">{{ hardcodesBySeverity.high?.length || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.hardcodes.highLabel') }}</div>
        </div>
        <div class="summary-card medium">
          <div class="summary-value">{{ hardcodesBySeverity.medium?.length || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.hardcodes.mediumLabel') }}</div>
        </div>
        <div class="summary-card low">
          <div class="summary-value">{{ hardcodesBySeverity.low?.length || 0 }}</div>
          <div class="summary-label">{{ $t('analytics.hardcodes.lowLabel') }}</div>
        </div>
        <div class="summary-card info">
          <div class="summary-value">{{ uniqueTypeCount }}</div>
          <div class="summary-label">{{ $t('analytics.hardcodes.uniqueTypes') }}</div>
        </div>
      </div>

      <!-- Hardcoded Values by Severity Group -->
      <div class="accordion-groups">
        <div
          v-for="(group, severity) in hardcodesBySeverity"
          :key="severity"
          v-show="group && group.length > 0"
          class="accordion-group"
        >
          <div
            class="accordion-header"
            @click="toggleGroup(String(severity))"
          >
            <div class="header-info">
              <i :class="isGroupExpanded(severity) ? 'fas fa-chevron-down' : 'fas fa-chevron-right'"></i>
              <span class="header-name">{{ formatSeverityGroup(String(severity)) }}</span>
              <span class="header-count">({{ group.length }})</span>
            </div>
            <div class="header-badges">
              <span class="severity-badge" :class="severity">{{ severity }}</span>
            </div>
          </div>
          <transition name="accordion">
            <div v-if="isGroupExpanded(severity)" class="accordion-items">
              <div
                v-for="(hc, index) in visible(severity, group)"
                :key="index"
                class="list-item"
                :class="`item-${severity}`"
              >
                <div class="item-header">
                  <span class="item-type">{{ hc.type }}</span>
                  <span class="item-location">{{ hc.file }}:{{ hc.line }}</span>
                </div>
                <div class="item-body">
                  <div v-if="hc.variable_name" class="item-row">
                    <span class="item-label">{{ $t('analytics.hardcodes.variable') }}:</span>
                    <code class="item-code">{{ hc.variable_name }}</code>
                  </div>
                  <div class="item-row">
                    <span class="item-label">{{ $t('analytics.hardcodes.value') }}:</span>
                    <code class="item-code">{{ hc.value }}</code>
                  </div>
                  <div v-if="hc.suggested_env_var" class="item-row">
                    <span class="item-label">{{ $t('analytics.hardcodes.suggestedEnvVar') }}:</span>
                    <code class="item-code item-env-var">{{ hc.suggested_env_var }}</code>
                  </div>
                </div>
              </div>
              <TruncationNotice :shown="shown(severity, group.length)" :total="group.length" :step="20" @show-more="showMore(severity)" />
            </div>
          </transition>
        </div>
      </div>
    </div>
    <IconEmptyState
      v-else-if="!loading"
      icon="check-circle"
      :message="$t('analytics.hardcodes.emptyMessage')"
      variant="success"
    />
  </div>
</template>

<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss
/**
 * Hardcodes Section Component
 *
 * Displays hardcoded-value detection results grouped by severity.
 * Issue #5277: wire previously-fetched hardcodeAnalysis data into the UI.
 */

import { computed } from 'vue'
import { useShowMore } from '@autobot/ui'
import TruncationNotice from './TruncationNotice.vue'
import { useI18n } from 'vue-i18n'
import IconEmptyState from '@/components/ui/IconEmptyState.vue'
import { useExpansion } from '@/composables/useExpansion'
import type { HardcodedValue } from '@/composables/analytics/analyticsTypes'
import Icon from '@/components/ui/Icon.vue'

const { t } = useI18n()

interface Props {
  hardcodes: HardcodedValue[]
  /**
   * #5368: when true, render a spinner in place of the empty-state
   * message so users don't misread a running scan as "no results".
   */
  loading?: boolean
  /** A failed load is not "no hardcoded values detected" -- show it as a failure. */
  error?: string
}

const props = defineProps<Props>()

// #12741: a capped list is expandable; the notice below it is the control.
const PAGE_SIZE = 20
const { visible, shown, showMore } = useShowMore(PAGE_SIZE, () => props.hardcodes)
const emit = defineEmits<{
  export: [format: 'md' | 'json']
}>()

const groupExpansion = useExpansion<string>()
const isGroupExpanded = groupExpansion.isExpanded

const hardcodesBySeverity = computed(() => {
  const groups: Record<string, HardcodedValue[]> = { high: [], medium: [], low: [] }
  props.hardcodes.forEach(h => {
    const sev = (h.severity || '').toLowerCase()
    if (sev === 'high' || sev === 'critical') groups.high.push(h)
    else if (sev === 'medium') groups.medium.push(h)
    else groups.low.push(h)
  })
  return groups
})

const uniqueTypeCount = computed(
  () => new Set(props.hardcodes.map(h => h.type).filter(Boolean)).size,
)

const toggleGroup = (severity: string) => {
  groupExpansion.toggle(severity)
}

const formatSeverityGroup = (severity: string): string => {
  const key = `analytics.hardcodes.severityGroups.${severity}`
  const translated = t(key)
  return translated !== key ? translated : severity
}
</script>

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>

<style scoped>

.section-loading i {
  color: var(--warn-fg);
}

.severity-badge {
  text-transform: capitalize;
}

.item-header {
  flex-wrap: wrap;
  gap: var(--spacing-2);
}

.item-type {
  padding: var(--spacing-0-5) var(--spacing-2);
  border-radius: var(--radius-default);
  font-size: var(--text-xs);
  font-weight: var(--font-semibold);
  background: var(--idle-bg);
  color: var(--idle-fg);
  text-transform: capitalize;
}

.item-body {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
}

.item-row {
  display: flex;
  align-items: baseline;
  gap: var(--spacing-2);
  font-size: var(--text-xs);
}

.item-label {
  color: var(--text-muted);
  min-width: 100px;
  flex-shrink: 0;
}

.item-code {
  color: var(--text-secondary);
  font-family: var(--font-mono);
  background: var(--bg-tertiary);
  padding: var(--spacing-0-5) var(--spacing-1);
  border-radius: var(--radius-default);
  word-break: break-all;
}

.item-code.item-env-var {
  color: var(--ok-fg);
  background: var(--ok-bg);
}
</style>
