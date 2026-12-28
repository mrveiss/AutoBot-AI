<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- One security, performance or Redis finding row of the code intelligence scores panel (#23164). -->
<template>
  <div class="finding-item" :class="severityClass">
    <div class="finding-header">
      <span class="finding-severity" :class="severityClass">
        {{ severity }}
      </span>
      <span class="finding-type">{{ type }}</span>
    </div>
    <div class="finding-description">{{ description }}</div>
    <div class="finding-location">
      <Icon name="file-code" />
      {{ filePath }}
      <span v-if="lineStart">:{{ lineStart }}</span>
    </div>
    <div v-if="recommendation" class="finding-recommendation">
      <Icon name="lightbulb" /> {{ recommendation }}
    </div>
    <div v-if="owaspCategory" class="finding-owasp">
      <Icon name="tag" /> {{ $t('analytics.codebase.intelligence.owaspCategory', { category: owaspCategory }) }}
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import Icon from '@/components/ui/Icon.vue'

const props = defineProps<{
  severity: string
  type: string
  description: string
  filePath: string
  lineStart?: number | null
  recommendation?: string | null
  owaspCategory?: string | null
}>()

const SEVERITIES = ['critical', 'high', 'medium', 'low']

const severityClass = computed(() => {
  const level = props.severity?.toLowerCase()
  return `severity-${SEVERITIES.includes(level) ? level : 'info'}`
})
</script>

<style scoped src="@/components/analytics/styles/finding-item-shared.css"></style>
