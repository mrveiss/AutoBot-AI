<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  What the org canvas says about its tool reads (#14597, #14844). A failed read must never look like
  "this company uses no tools" or "nothing is missing" (#14064, #13617, #14556), and each has a Retry.
-->
<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton } from '@autobot/ui'

const props = defineProps<{
  failed: boolean
  attempted: boolean
  nodeCount: number
  catalogueFailed: boolean
  shortfallFailed: boolean
}>()
const emit = defineEmits<{ (e: 'retry-tools' | 'retry-catalogue' | 'retry-shortfall'): void }>()
const { t } = useI18n()

const failures = computed(() => {
  const reads = [
    [props.failed, 'canvas-tools-unavailable', 'llc.orgChart.canvasToolsUnavailable', 'retry-tools'],
    [props.catalogueFailed, 'canvas-catalogue-unavailable', 'llc.toolScreens.catalogueFailed', 'retry-catalogue'],
    [props.shortfallFailed, 'canvas-shortfall-unavailable', 'llc.toolScreens.shortfallFailed', 'retry-shortfall'],
  ] as const
  return reads.filter(([failed]) => failed).map(([, id, key, event]) => ({ id, key, event }))
})
const noTools = computed(() => !props.failed && props.attempted && props.nodeCount === 0)
</script>

<template>
  <div
    v-for="failure in failures"
    :key="failure.id"
    class="flex items-center justify-between gap-3 border-b border-autobot-border bg-autobot-bg-secondary
      px-3 py-2 text-xs text-autobot-text-muted"
    role="alert"
  >
    <span :data-testid="failure.id">{{ t(failure.key) }}</span>
    <BaseButton variant="secondary" size="xs" :data-testid="`${failure.id}-retry`"
      @click="emit(failure.event as 'retry-tools')">
      {{ t('common.retry') }}
    </BaseButton>
  </div>
  <p
    v-if="noTools"
    class="border-b border-autobot-border bg-autobot-bg-secondary px-3 py-2 text-xs text-autobot-text-muted"
    data-testid="canvas-no-tools"
  >
    {{ t('llc.orgChart.canvasNoToolsDefined') }}
  </p>
</template>
