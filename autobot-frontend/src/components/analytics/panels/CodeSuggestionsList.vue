<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  The code suggestions of the code intelligence scores panel (#3073).
-->
<template>
  <!-- Suggestions Section (#3073) -->
  <div v-if="suggestions && suggestions.length > 0" class="suggestions-section">
    <h4>
      <Icon name="lightbulb" />
      {{ $t('analytics.codebase.intelligence.suggestionsTitle') }}
      <span class="suggestions-count">{{ suggestions.length }}</span>
    </h4>
    <div class="suggestions-list">
      <div
        v-for="suggestion in suggestions"
        :key="suggestion.id"
        class="suggestion-item"
        :class="'priority-' + suggestion.priority"
      >
        <div class="suggestion-header">
          <span class="suggestion-type-badge">{{ suggestion.type }}</span>
          <span class="suggestion-priority" :class="'priority-' + suggestion.priority">
            {{ suggestion.priority }}
          </span>
        </div>
        <div class="suggestion-title">{{ suggestion.title }}</div>
        <div class="suggestion-description">{{ suggestion.description }}</div>
        <div class="suggestion-impact">
          <Icon name="chart-line" /> {{ suggestion.impact }}
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import type { CodeSuggestion } from './codebaseIntelligenceScoresTypes'

defineProps<{ suggestions: CodeSuggestion[] }>()
</script>

<style scoped>
/* Suggestions Section (#3073) */
.suggestions-section {
  margin-top: var(--spacing-6);
  padding: var(--spacing-5);
  background: var(--bg-card);
  border-radius: var(--radius-xl);
  border: 1px solid var(--border-default);
}

.suggestions-section h4 {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  color: var(--text-primary);
  margin-bottom: var(--spacing-4);
  font-size: 1.05em;
  font-weight: 600;
}

.suggestions-section h4 > .icon { color: var(--warn-fg); }

.suggestions-count {
  padding: var(--spacing-0-5) var(--spacing-2);
  background: var(--warn-bg);
  border-radius: var(--radius-xl);
  font-size: 0.75em;
  color: var(--warn-fg);
}

.suggestions-list {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-3);
}

.suggestion-item {
  padding: var(--spacing-3-5) var(--spacing-4);
  background: var(--bg-secondary);
  border-radius: var(--radius-lg);
  border-left: 4px solid var(--text-tertiary);
}

.suggestion-item.priority-high { border-left-color: var(--color-error); }
.suggestion-item.priority-medium { border-left-color: var(--color-warning); }
.suggestion-item.priority-low { border-left-color: var(--chart-green); }

.suggestion-header {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  margin-bottom: var(--spacing-1-5);
}

.suggestion-type-badge {
  padding: var(--spacing-0-5) var(--spacing-2);
  background: var(--info-bg);
  border-radius: var(--radius-default);
  font-size: 0.75em;
  color: var(--info-fg);
  text-transform: capitalize;
}

.suggestion-priority {
  padding: var(--spacing-0-5) var(--spacing-2);
  border-radius: var(--radius-default);
  font-size: 0.7em;
  font-weight: 600;
  text-transform: uppercase;
}

.suggestion-priority.priority-high {
  background: var(--warn-bg);
  color: var(--warn-fg);
}

.suggestion-priority.priority-medium {
  background: var(--info-bg);
  color: var(--info-fg);
}

.suggestion-priority.priority-low {
  background: var(--idle-bg);
  color: var(--idle-fg);
}

.suggestion-title {
  font-weight: 600;
  color: var(--text-primary);
  font-size: 0.95em;
  margin-bottom: var(--spacing-1);
}

.suggestion-description {
  color: var(--text-secondary);
  font-size: 0.85em;
  line-height: 1.5;
  margin-bottom: var(--spacing-1-5);
}

.suggestion-impact {
  font-size: 0.8em;
  color: var(--text-muted);
}

.suggestion-impact .icon {
  color: var(--chart-green);
  margin-right: var(--spacing-1);
}
</style>
