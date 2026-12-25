<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<script setup lang="ts">
import { ref, onMounted, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useWaveform } from '@/composables/transcriber/useWaveform'

const props = defineProps<{ audioUrl: string; peaks?: number[] }>()
const emit = defineEmits<{ (e: 'seek', seconds: number): void; (e: 'failed'): void }>()

const { t } = useI18n()
const container = ref<HTMLElement | null>(null)
const { currentTime, duration, isPlaying, init, seekTo, togglePlay } = useWaveform(container, onFailed)

// One load reports one failure, whether it comes as an event, a rejection or both.
let reported = false
function onFailed() {
  if (reported) return
  reported = true
  emit('failed')
}

function load(url: string) {
  reported = false
  return init(url, props.peaks).catch(onFailed)
}

// After a refused request: load again and go back to where playback was.
async function reload() {
  const position = currentTime.value
  await load(props.audioUrl)
  if (!reported && position > 0) seekTo(position)
}
onMounted(() => load(props.audioUrl))
watch(() => props.audioUrl, load)

// Emit progress so the parent view can sync the active segment in SegmentTable.
watch(currentTime, (seconds) => emit('seek', seconds))

// Exposed so the parent view can seek the player when a segment is clicked.
defineExpose({ seekTo, reload })

function fmt(s: number) {
  const m = Math.floor(s / 60), sec = Math.floor(s % 60)
  return `${m}:${sec.toString().padStart(2, '0')}`
}
</script>

<template>
  <div class="waveform-player">
    <div ref="container" class="waveform-container" />
    <div class="waveform-controls">
      <button class="btn btn-icon" @click="togglePlay" :aria-label="t(isPlaying ? 'transcriber.player.pause' : 'transcriber.player.play')">
        <span v-if="isPlaying">⏸</span>
        <span v-else>▶</span>
      </button>
      <span class="waveform-time">{{ fmt(currentTime) }} / {{ fmt(duration) }}</span>
    </div>
  </div>
</template>
