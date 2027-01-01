<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- Author: mrveiss -->

<!-- Issue #21366: build (or rebuild) the code graph of the selected source and show how the build is going. -->
<template>
  <div class="flex flex-col gap-2 mb-4">
    <BaseButton
      class="self-start"
      variant="secondary"
      :loading="phase === 'running'"
      :disabled="phase === 'running'"
      @click="rebuild(true)"
    >
      <template #icon-left><Icon name="sync-alt" /></template>
      {{ phase === 'running' ? $t('analytics.codebase.rebuildGraph.running') : $t('analytics.codebase.rebuildGraph.action') }}
    </BaseButton>

    <div v-if="phase === 'running'" class="flex items-center gap-2" role="status">
      <progress class="w-64 max-w-full" max="100" :value="progressPercent" />
      <span>{{ progressMessage }}</span>
    </div>
    <p v-else-if="phase === 'done'" class="flex items-center gap-2 m-0 text-autobot-success" role="status">
      <Icon name="check-circle" /> {{ $t('analytics.codebase.rebuildGraph.done') }}
    </p>
    <p v-else-if="phase === 'partial'" class="flex items-center gap-2 m-0 text-autobot-warning" role="status">
      <Icon name="exclamation-triangle" /> {{ $t('analytics.codebase.rebuildGraph.partial', { message: resultMessage }) }}
    </p>
    <p v-else-if="phase === 'failed'" class="flex items-center gap-2 m-0 text-autobot-error" role="alert">
      <Icon name="exclamation-triangle" /> {{ errorMessage }}
    </p>
  </div>
</template>

<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { useCodeGraphRebuild } from '@/composables/analytics/useCodeGraphRebuild'

// The route requires the code source (#21010); the view that owns the source selection scopes the call.
const props = defineProps<{ withSourceId: (url: string) => string }>()

const { phase, errorMessage, resultMessage, progressPercent, progressMessage, rebuild } = useCodeGraphRebuild({
  withSourceId: props.withSourceId,
})
</script>
