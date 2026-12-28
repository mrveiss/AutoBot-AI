<!-- AutoBot - Knowledge Graph Pipeline (Issue #759) -->
<template>
  <div class="summaries-page">
    <BaseSegmented
      class="mx-6 mt-4 self-start"
      :model-value="view"
      :options="views"
      :aria-label="$t('knowledge.summaries.page.viewLabel')"
      @update:model-value="showView"
    >
      <template #option="{ option }">
        <Icon :name="option.value === 'search' ? 'search' : 'file-alt'" /> {{ option.label }}
      </template>
    </BaseSegmented>

    <!-- Search View -->
    <SummarySearch
      v-if="view === 'search' && !drillDownId"
      @drill-down="handleDrillDown"
    />

    <!-- Document Overview View -->
    <div v-if="view === 'overview' && !drillDownId" class="overview-section">
      <div class="doc-id-input">
        <label for="doc-id">{{ $t('knowledge.summaries.page.documentId') }}</label>
        <div class="input-row">
          <input
            id="doc-id"
            v-model="documentId"
            type="text"
            :placeholder="$t('knowledge.summaries.page.documentIdPlaceholder')"
            class="form-input"
            @keydown.enter="loadOverview"
          />
          <button
            class="load-btn"
            :disabled="!documentId.trim()"
            @click="loadOverview"
          >
            <Icon name="eye" /> {{ $t('knowledge.summaries.page.load') }}
          </button>
        </div>
      </div>

      <DocumentOverview
        v-if="activeDocId"
        :document-id="activeDocId"
        @drill-down="handleDrillDown"
      />
    </div>

    <!-- Drill-Down View -->
    <div v-if="drillDownId" class="drill-down-section">
      <button class="back-btn" @click="drillDownId = null">
        <Icon name="arrow-left" /> {{ $t('knowledge.summaries.page.backTo') }}
        {{ view === 'search' ? $t('knowledge.summaries.page.search') : $t('knowledge.summaries.page.documentOverview') }}
      </button>
      <DrillDownViewer :summary-id="drillDownId" />
    </div>
  </div>
</template>

<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

import Icon from '@/components/ui/Icon.vue'
import { BaseSegmented, type SegmentedOption } from '@autobot/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import SummarySearch from './SummarySearch.vue'
import DocumentOverview from './DocumentOverview.vue'
import DrillDownViewer from './DrillDownViewer.vue'

type View = 'search' | 'overview'

const { t } = useI18n()
const view = ref<View>('search')
const views = computed<SegmentedOption<View>[]>(() => [
  { value: 'search', label: t('knowledge.summaries.page.search') },
  { value: 'overview', label: t('knowledge.summaries.page.documentOverview') },
])
const documentId = ref('')
const activeDocId = ref('')
const drillDownId = ref<string | null>(null)

/** The two views replace an open summary, so a choice also leaves it. */
function showView(next: View): void {
  view.value = next
  drillDownId.value = null
}

function loadOverview(): void {
  if (documentId.value.trim()) {
    activeDocId.value = documentId.value.trim()
  }
}

function handleDrillDown(summaryId: string): void {
  drillDownId.value = summaryId
}
</script>

<style scoped>
.summaries-page {
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow-y: auto;
}

/* Overview Section */
.overview-section {
  display: flex;
  flex-direction: column;
}

.doc-id-input {
  padding: var(--spacing-lg);
  padding-bottom: var(--spacing-0);
}

.doc-id-input label {
  display: block;
  font-size: var(--text-sm);
  font-weight: var(--font-semibold);
  color: var(--text-primary);
  margin-bottom: var(--spacing-xs);
}

.input-row {
  display: flex;
  gap: var(--spacing-sm);
}

.form-input {
  flex: 1;
  padding: var(--spacing-sm) var(--spacing-md);
  background: var(--bg-card);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  color: var(--text-primary);
  font-size: var(--text-sm);
}

.form-input:focus {
  outline: none;
  border-color: var(--color-primary);
}
.form-input:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

.load-btn {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
  padding: var(--spacing-sm) var(--spacing-md);
  background: var(--color-primary);
  border: none;
  border-radius: var(--radius-md);
  color: var(--text-on-primary);
  font-size: var(--text-sm);
  cursor: pointer;
}

.load-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* Drill-Down Section */
.drill-down-section {
  display: flex;
  flex-direction: column;
}

.back-btn {
  display: inline-flex;
  align-items: center;
  gap: var(--spacing-sm);
  margin: var(--spacing-md) var(--spacing-lg) 0;
  padding: var(--spacing-xs) var(--spacing-md);
  background: var(--bg-card);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  color: var(--text-secondary);
  font-size: var(--text-sm);
  cursor: pointer;
  align-self: flex-start;
}

.back-btn:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}
</style>
