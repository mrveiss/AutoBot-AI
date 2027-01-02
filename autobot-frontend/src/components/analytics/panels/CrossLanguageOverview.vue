<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->

<!-- The figures of a cross-language result, and what is missing from it (#22612) -->
<template>
  <div>
  <div class="summary-cards">
    <div class="summary-card total">
      <div class="summary-value">
        {{ analysis.python_files_analyzed + analysis.typescript_files_analyzed + analysis.vue_files_analyzed }}
      </div>
      <div class="summary-label">{{ $t('analytics.codebase.crossLanguage.filesAnalyzed') }}</div>
    </div>
    <div class="summary-card critical">
      <div class="summary-value">{{ analysis.critical_issues }}</div>
      <div class="summary-label">{{ $t('analytics.codebase.severity.critical') }}</div>
    </div>
    <div class="summary-card warning">
      <div class="summary-value">{{ analysis.high_issues }}</div>
      <div class="summary-label">{{ $t('analytics.codebase.severity.high') }}</div>
    </div>
    <div class="summary-card info">
      <div class="summary-value">{{ countOf('dto_mismatches') }}</div>
      <div class="summary-label">{{ $t('analytics.codebase.crossLanguage.dtoMismatches') }}</div>
    </div>
    <div class="summary-card success">
      <div class="summary-value">{{ countOf('pattern_matches') }}</div>
      <div class="summary-label">{{ $t('analytics.codebase.crossLanguage.semanticMatches') }}</div>
    </div>
  </div>

  <div v-if="analysis.incomplete?.length" class="error-state incomplete-note">
    <Icon name="exclamation-triangle" />
    {{ $t('analytics.codebase.crossLanguage.incomplete', { reasons: analysis.incomplete.join('; ') }) }}
  </div>

  <div v-for="section in analysis.unread_sections" :key="section" class="error-state unread-section">
    <Icon name="exclamation-triangle" />
    {{ $t('analytics.codebase.crossLanguage.sectionUnread', { section: $t(SECTION_TITLES[section]) }) }}
    <button @click="emit('refresh')" class="btn-link">
      {{ $t('analytics.codebase.actions.retry') }}
    </button>
  </div>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import type { CrossLanguageSection } from '@/composables/analytics/codeIntelTypes'

interface Overview {
  python_files_analyzed: number
  typescript_files_analyzed: number
  vue_files_analyzed: number
  critical_issues: number
  high_issues: number
  dto_mismatches: unknown[]
  api_contract_mismatches: unknown[]
  validation_duplications: unknown[]
  pattern_matches: unknown[]
  incomplete?: string[]
  unread_sections?: CrossLanguageSection[]
}

const props = defineProps<{ analysis: Overview }>()
const emit = defineEmits<{ refresh: [] }>()

const SECTION_TITLES: Record<CrossLanguageSection, string> = {
  dto_mismatches: 'analytics.codebase.crossLanguage.dtoTypeMismatches',
  api_contract_mismatches: 'analytics.codebase.crossLanguage.apiContractIssues',
  validation_duplications: 'analytics.codebase.crossLanguage.validationDuplications',
  pattern_matches: 'analytics.codebase.crossLanguage.semanticPatternMatches',
}

/** A list that could not be read has no count. */
const countOf = (section: CrossLanguageSection): number | string =>
  props.analysis.unread_sections?.includes(section) ? '—' : (props.analysis[section]?.length ?? 0)
</script>

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>
