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

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>
