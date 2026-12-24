<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { computed } from 'vue'
import type { PlaybackClock } from '@/composables/transcriber/segmentEditing'
import type { Segment } from '@/composables/transcriber/useTranscriberApi'

const props = defineProps<{ words: NonNullable<Segment['words']>; active: boolean; playback?: PlaybackClock }>()

// Only the words of the active segment follow the player, and only when the spoken word changes.
const spoken = computed(() => {
  const time = props.active ? props.playback?.time.value : undefined
  return time === undefined ? -1 : props.words.findIndex((word) => time >= word.start && time < word.end)
})
</script>

<template>
  <span
    v-for="(word, index) in words"
    :key="index"
    class="segment-word"
    :class="{ 'segment-word-active': index === spoken }"
  >{{ word.word }}{{ ' ' }}</span>
</template>

<style scoped>
.segment-word-active {
  background: var(--color-primary-light);
  border-radius: 0.2rem;
}
</style>
