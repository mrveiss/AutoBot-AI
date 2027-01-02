<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  The Markdown and JSON export buttons of one Codebase Analytics section (#24509). Off with a reason when
  there is nothing to export (#24631).
-->
<template>
  <SectionButton
    class="export-btn"
    icon="file-alt"
    label="MD"
    :reason="reason"
    :title="reason || $t('analytics.codebase.actions.exportMarkdown')"
    @click="emit('export', 'md')"
  />
  <SectionButton
    class="export-btn"
    icon="file-code"
    label="JSON"
    :reason="reason"
    :title="reason || $t('analytics.codebase.actions.exportJson')"
    @click="emit('export', 'json')"
  />
</template>

<script setup lang="ts">
import SectionButton from '@/components/analytics/SectionButton.vue'

withDefaults(defineProps<{ reason?: string }>(), { reason: '' })
const emit = defineEmits<{ export: [format: 'md' | 'json'] }>()
</script>
