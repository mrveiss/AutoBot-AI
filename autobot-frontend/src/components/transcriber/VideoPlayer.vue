<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'

defineProps<{ videoUrl: string }>()
const emit = defineEmits<{ (e: 'seek', seconds: number): void }>()
const { t } = useI18n()
const video = ref<HTMLVideoElement | null>(null)

function seekTo(seconds: number) {
  if (video.value) video.value.currentTime = seconds
}

defineExpose({ seekTo })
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
