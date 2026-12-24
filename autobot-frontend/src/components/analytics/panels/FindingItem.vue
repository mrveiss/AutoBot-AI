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

<style scoped>
.finding-item {
  background: rgba(15, 23, 42, 0.6);
  border-radius: var(--radius-lg);
  padding: var(--spacing-3-5) var(--spacing-4);
  margin-bottom: var(--spacing-2-5);
  border-left: 4px solid var(--text-tertiary);
  transition: all var(--duration-200) var(--ease-out);
}

.finding-item:last-child { margin-bottom: var(--spacing-0); }
.finding-item:hover { background: rgba(15, 23, 42, 0.8); }

.finding-item.severity-critical {
  border-left-color: var(--color-error);
  background: rgba(239, 68, 68, 0.08);
}

.finding-item.severity-high {
  border-left-color: var(--chart-orange);
  background: rgba(249, 115, 22, 0.08);
}

.finding-item.severity-medium {
  border-left-color: var(--color-warning);
  background: rgba(234, 179, 8, 0.08);
}

.finding-item.severity-low {
  border-left-color: var(--chart-green);
  background: rgba(34, 197, 94, 0.08);
}

.finding-item.severity-info {
  border-left-color: var(--chart-blue);
  background: rgba(59, 130, 246, 0.08);
}

.finding-header {
  display: flex;
  align-items: center;
  gap: var(--spacing-2-5);
  margin-bottom: var(--spacing-2);
  flex-wrap: wrap;
}

.finding-severity {
  padding: var(--spacing-0-5) var(--spacing-2);
  border-radius: var(--radius-default);
  font-size: 0.75em;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.finding-severity.severity-critical {
  background: rgba(239, 68, 68, 0.3);
  color: var(--color-error-light);
}

.finding-severity.severity-high {
  background: rgba(249, 115, 22, 0.3);
  color: var(--chart-orange-light);
}

.finding-severity.severity-medium {
  background: rgba(234, 179, 8, 0.3);
  color: var(--color-warning-light);
}

.finding-severity.severity-low {
  background: rgba(34, 197, 94, 0.3);
  color: var(--color-success-light);
}

.finding-severity.severity-info {
  background: rgba(59, 130, 246, 0.3);
  color: var(--color-info-light);
}

.finding-type {
  color: var(--text-secondary);
  font-weight: 500;
  font-size: 0.9em;
}

/* The scanners do not send a finding category yet (#23712). */
.finding-category {
  padding: var(--spacing-0-5) var(--spacing-2);
  background: rgba(71, 85, 105, 0.5);
  border-radius: var(--radius-default);
  font-size: 0.75em;
  color: var(--text-muted);
}

.finding-description {
  color: var(--text-secondary);
  font-size: 0.9em;
  line-height: 1.5;
  margin-bottom: var(--spacing-2-5);
}

.finding-location {
  display: flex;
  align-items: center;
  gap: var(--spacing-1-5);
  color: var(--text-tertiary);
  font-size: 0.85em;
  font-family: 'JetBrains Mono', 'Fira Code', monospace;
}

.finding-location .icon { color: var(--chart-indigo); }

/* The scanners do not send a function name yet (#23712). */
.finding-location .function-name {
  color: var(--chart-indigo-light);
  font-style: italic;
}

.finding-recommendation {
  margin-top: var(--spacing-2-5);
  padding: var(--spacing-2-5) var(--spacing-3);
  background: rgba(34, 197, 94, 0.1);
  border-radius: var(--radius-md);
  border-left: 3px solid var(--chart-green);
  color: var(--color-success-light);
  font-size: 0.85em;
  line-height: 1.4;
}

.finding-recommendation .icon {
  color: var(--chart-green);
  margin-right: var(--spacing-1-5);
}

.finding-owasp {
  margin-top: var(--spacing-2);
  color: var(--text-muted);
  font-size: 0.8em;
}

.finding-owasp .icon {
  color: var(--chart-orange);
  margin-right: var(--spacing-1);
}
</style>
