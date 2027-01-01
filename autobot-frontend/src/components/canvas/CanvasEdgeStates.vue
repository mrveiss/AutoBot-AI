<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss | Author: mrveiss -->
<template>
  <!-- Empty state -->
  <div
    v-if="state === 'empty'"
    class="flex flex-col items-center justify-center h-full gap-4 text-center p-8"
    data-testid="edge-empty"
  >
    <Icon name="file-alt" :stroke-width="1" class="size-16! text-autobot-text-tertiary" />
    <h3 class="text-lg font-medium text-autobot-text-secondary">Your canvas is empty</h3>
    <button
      class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:opacity-90 flex items-center gap-2"
      aria-label="Add your first cell"
      @click="$emit('add-cell')"
    >
      <span class="text-lg" aria-hidden="true">+</span> Add your first cell
    </button>
  </div>

  <!-- Agent working (pre-stream, non-blocking) -->
  <div
    v-else-if="state === 'agent-working'"
    class="flex items-center gap-3 px-4 py-2 bg-autobot-bg-secondary border-b border-autobot-border text-sm text-autobot-text-secondary"
    role="status"
    aria-live="polite"
    data-testid="edge-agent-working"
  >
    <span class="animate-spin text-base" aria-hidden="true">⟳</span>
    Agent is working…
  </div>

  <!-- Stream error -->
  <div
    v-else-if="state === 'stream-error'"
    class="flex items-center gap-3 px-4 py-3 bg-autobot-error/10 border border-autobot-error/30 rounded m-4 text-sm"
    role="alert"
    data-testid="edge-stream-error"
  >
    <span class="text-autobot-error" aria-hidden="true">⚠</span>
    <span class="flex-1 text-autobot-text-primary">Stream failed. What would you like to do?</span>
    <button aria-label="Keep partial cell content" class="px-3 py-1 rounded border border-autobot-border text-xs hover:bg-autobot-bg-hover" @click="$emit('keep')">Keep</button>
    <button aria-label="Retry stream" class="px-3 py-1 rounded border border-autobot-border text-xs hover:bg-autobot-bg-hover" @click="$emit('retry')">Retry</button>
    <button aria-label="Discard errored cell" class="px-3 py-1 rounded border border-autobot-error text-autobot-error text-xs hover:bg-autobot-error-bg" @click="$emit('discard')">Discard</button>
  </div>

  <!-- Canvas load error -->
  <div
    v-else-if="state === 'load-error'"
    class="flex flex-col items-center justify-center h-full gap-4 text-center p-8"
    role="alert"
    data-testid="edge-load-error"
  >
    <span class="text-4xl" aria-hidden="true">⚠</span>
    <h3 class="text-lg font-medium">Failed to load canvas</h3>
    <button
      class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded hover:opacity-90"
      aria-label="Retry loading canvas"
      @click="$emit('retry')"
    >
      Retry
    </button>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
defineProps<{
  state: 'empty' | 'agent-working' | 'stream-error' | 'load-error' | null
}>()
defineEmits<{
  'add-cell': []
  keep: []
  retry: []
  discard: []
}>()
</script>
