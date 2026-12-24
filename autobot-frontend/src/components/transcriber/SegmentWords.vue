<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import type { Segment } from '@/composables/transcriber/useTranscriberApi'

// A row of its own, so playback re-renders the words of the active segment only.
defineProps<{ words: NonNullable<Segment['words']>; time: number | null }>()
</script>

<template>
  <span
    v-for="(word, index) in words"
    :key="index"
    class="segment-word"
    :class="{ 'segment-word-active': time !== null && time >= word.start && time < word.end }"
  >{{ word.word }}{{ ' ' }}</span>
</template>

<style scoped>
.segment-word-active {
  background: var(--color-primary-light);
  border-radius: 0.2rem;
}
</style>
