<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  The Markdown and JSON export buttons of one Codebase Analytics section (#24509).
-->
<template>
  <div class="section-export-buttons">
    <button type="button" class="export-btn" :title="$t('analytics.codebase.actions.exportMarkdown')" @click="emit('export', 'md')">
      <Icon name="file-alt" /> MD
    </button>
    <button type="button" class="export-btn" :title="$t('analytics.codebase.actions.exportJson')" @click="emit('export', 'json')">
      <Icon name="file-code" /> JSON
    </button>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'

const emit = defineEmits<{ export: [format: 'md' | 'json'] }>()
</script>

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>
