<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- Author: mrveiss -->

<!-- Issue #21366: build (or rebuild) the code graph of the selected source and show how the build is going. -->
<template>
  <div class="graph-rebuild">
    <button
      type="button"
      class="action-btn"
      :disabled="phase === 'running'"
      @click="rebuild()"
    >
      <Icon :name="phase === 'running' ? 'spinner' : 'sync-alt'" :class="{ 'fa-spin': phase === 'running' }" />
      {{ phase === 'running' ? $t('analytics.codebase.rebuildGraph.running') : $t('analytics.codebase.rebuildGraph.action') }}
    </button>

    <div v-if="phase === 'running'" class="rebuild-status" role="status">
      <progress class="rebuild-progress" max="100" :value="progressPercent" />
      <span class="rebuild-message">{{ progressMessage }}</span>
    </div>
    <p v-else-if="phase === 'done'" class="rebuild-status rebuild-done" role="status">
      <Icon name="check-circle" /> {{ $t('analytics.codebase.rebuildGraph.done') }}
    </p>
    <p v-else-if="phase === 'failed'" class="rebuild-status rebuild-failed" role="alert">
      <Icon name="exclamation-triangle" /> {{ errorMessage }}
    </p>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import { useCodeGraphRebuild } from '@/composables/analytics/useCodeGraphRebuild'

// The route requires the code source (#21010); the view that owns the source selection scopes the call.
const props = defineProps<{ withSourceId: (url: string) => string }>()

const { phase, errorMessage, progressPercent, progressMessage, rebuild } = useCodeGraphRebuild({
  withSourceId: props.withSourceId,
})
</script>

<style scoped>
.graph-rebuild {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-sm, 0.5rem);
  margin-bottom: var(--spacing-md, 1rem);
}

.rebuild-status {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm, 0.5rem);
  margin: 0;
}

.rebuild-progress {
  flex: 0 1 16rem;
}

.rebuild-done {
  color: var(--color-success);
}

.rebuild-failed {
  color: var(--color-danger);
}
</style>
