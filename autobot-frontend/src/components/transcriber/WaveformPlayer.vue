<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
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

const SKIP_S = 10

function skip(delta: number) {
  seekTo(Math.min(duration.value, Math.max(0, currentTime.value + delta)))
}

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
    <!-- The drawn waveform takes a pointer only: these are its keyboard equivalents (#23668). -->
    <div class="waveform-controls flex flex-wrap items-center gap-2">
      <BaseButton variant="ghost" size="sm" class="waveform-back" :aria-label="t('transcriber.player.back')" :title="t('transcriber.player.back')" @click="skip(-SKIP_S)">
        <span aria-hidden="true">⏪</span>
      </BaseButton>
      <BaseButton variant="ghost" size="sm" class="waveform-play" :aria-label="t(isPlaying ? 'transcriber.player.pause' : 'transcriber.player.play')" @click="togglePlay">
        <span aria-hidden="true">{{ isPlaying ? '⏸' : '▶' }}</span>
      </BaseButton>
      <BaseButton variant="ghost" size="sm" class="waveform-forward" :aria-label="t('transcriber.player.forward')" :title="t('transcriber.player.forward')" @click="skip(SKIP_S)">
        <span aria-hidden="true">⏩</span>
      </BaseButton>
      <input
        type="range"
        class="waveform-position min-w-0 flex-1 basis-24"
        min="0"
        step="1"
        :max="Math.floor(duration)"
        :value="Math.floor(currentTime)"
        :aria-label="t('transcriber.player.position')"
        :aria-valuetext="`${fmt(currentTime)} / ${fmt(duration)}`"
        @input="seekTo(Number(($event.target as HTMLInputElement).value))"
      />
      <span class="waveform-time whitespace-nowrap font-mono text-sm">{{ fmt(currentTime) }} / {{ fmt(duration) }}</span>
    </div>
  </div>
</template>
