<!--
  AutoBot - AI-Powered Automation Platform
  Copyright (c) 2026 mrveiss
  Author: mrveiss

  NPUUsageBar - one usage figure of an NPU worker with its bar. A figure the worker did not
  report has its words and no bar, because an empty bar reads as 0 (#24126).
-->
<script setup lang="ts">
import { computed } from 'vue'
import { BaseProgress } from '@autobot/ui'

const props = defineProps<{
  label: string
  /** The figure as the page writes it. */
  text: string
  percent: number | null | undefined
}>()

const variant = computed(() => {
  const percent = props.percent ?? 0
  if (percent >= 80) return 'error'
  return percent >= 60 ? 'warning' : 'success'
})
</script>

<template>
  <div>
    <div class="flex items-center justify-between text-xs text-autobot-text-tertiary mb-1">
      <span>{{ label }}</span>
      <span>{{ text }}</span>
    </div>
    <BaseProgress v-if="percent !== null && percent !== undefined" :value="percent" :label="label" :variant="variant" />
  </div>
</template>
