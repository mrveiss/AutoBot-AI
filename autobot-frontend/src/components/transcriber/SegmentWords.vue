<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { computed } from 'vue'
import type { PlaybackClock, TimedPiece } from '@/composables/transcriber/segmentEditing'

const props = defineProps<{ words: TimedPiece[]; active: boolean; playback?: PlaybackClock }>()

// Only the words of the active segment follow the player, and only when the spoken word changes.
const spoken = computed(() => {
  const time = props.active ? props.playback?.time.value : undefined
  return time === undefined ? -1 : props.words.findIndex((word) => time >= word.start && time < word.end)
})
</script>

<template>
  <!-- The spoken word is the page's text and background swapped: a pair that reads in every theme and accent. -->
  <span
    v-for="(word, index) in words"
    :key="index"
    class="segment-word"
    :class="{ 'segment-word-active rounded-[0.2rem] bg-autobot-text-primary text-autobot-bg-primary': index === spoken }"
  >{{ word.text }}</span>
</template>
