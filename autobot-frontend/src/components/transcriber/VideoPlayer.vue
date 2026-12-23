<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'

defineProps<{ videoUrl: string }>()
const emit = defineEmits<{ (e: 'seek', seconds: number): void; (e: 'failed'): void }>()
const { t } = useI18n()
const video = ref<HTMLVideoElement | null>(null)

function seekTo(seconds: number) {
  if (video.value) video.value.currentTime = seconds
}

// After a refused request: load again and go back to where playback was.
function reload() {
  const element = video.value
  if (!element) return
  const position = element.currentTime
  element.load()
  element.currentTime = position
}

defineExpose({ seekTo, reload })
</script>

<template>
  <!-- Native controls: keyboard operable and labelled by the browser. -->
  <video
    ref="video"
    class="video-player"
    controls
    preload="metadata"
    playsinline
    :src="videoUrl"
    @error="emit('failed')"
    :aria-label="t('transcriber.video')"
    @timeupdate="emit('seek', video?.currentTime ?? 0)"
  />
</template>

<style scoped>
.video-player {
  width: 100%;
  max-height: 60vh;
  background: var(--bg-card);
}
</style>
