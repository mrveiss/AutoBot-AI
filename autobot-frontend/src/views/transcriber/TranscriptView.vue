<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<script setup lang="ts">
import { ref, computed, nextTick, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import AiAnalysisPanel from '@/components/transcriber/AiAnalysisPanel.vue'
import WaveformPlayer from '@/components/transcriber/WaveformPlayer.vue'
import VideoPlayer from '@/components/transcriber/VideoPlayer.vue'
import SegmentTable from '@/components/transcriber/SegmentTable.vue'
import RecordingNotices from '@/components/transcriber/RecordingNotices.vue'
import TranscriptVersions from '@/components/transcriber/TranscriptVersions.vue'
import SpeakersPanel from '@/components/transcriber/SpeakersPanel.vue'
import SpeakerSuggestions from '@/components/transcriber/SpeakerSuggestions.vue'
import { useI18n } from 'vue-i18n'
import {
  useTranscriberApi,
  type Recording,
  type Segment,
  type Speaker,
} from '@/composables/transcriber/useTranscriberApi'
import { useMediaPlayback } from '@/composables/transcriber/useMediaPlayback'
import { useTranscriberStore } from '@/stores/transcriber/useTranscriberStore'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('TranscriptView')

const route = useRoute()
const api = useTranscriberApi()
const { t } = useI18n()
const store = useTranscriberStore()

const recordingId = computed(() => Number(route.params.recordingId))

const recording = ref<Recording | null>(null)
const segments = ref<Segment[]>([])
const speakers = ref<Speaker[]>([])
const waveformPeaks = ref<number[]>([])
const currentTime = ref(0)
const loading = ref(true)
const error = ref<string | null>(null)

const player = ref<InstanceType<typeof WaveformPlayer> | InstanceType<typeof VideoPlayer> | null>(null)
// Search text and speaker filter over the transcript (#23667).
const query = ref('')
const speakerFilter = ref<number | null>(null)
const filtered = computed(() => {
  const needle = query.value.trim().toLocaleLowerCase()
  return segments.value.filter(
    (segment) =>
      (speakerFilter.value === null || segment.speaker_id === speakerFilter.value) &&
      (!needle || segment.text.toLocaleLowerCase().includes(needle)),
  )
})
const segmentOrder = computed(() => segments.value.map((s) => s.id))
const correctionError = ref(false)
const refreshError = ref(false)
const showAi = ref(false)

// Re-read the transcript in place: a full load would remount the player.
// Only the latest request may answer: an older one would bring back what has since been corrected.
let latestRead = 0
let readsUnderWay = 0
async function readTranscript() {
  const read = ++latestRead
  readsUnderWay++
  const transcript = await api.getTranscript(recordingId.value).finally(() => readsUnderWay--)
  if (read !== latestRead) return
  store.setTranscript(transcript)
  segments.value = transcript.segments
  speakers.value = transcript.speakers
}

async function refresh() {
  const read = latestRead + 1
  try {
    await readTranscript()
    if (read === latestRead) refreshError.value = false
  } catch (err) {
    logger.error('Failed to read the transcript again', err)
    if (read === latestRead) refreshError.value = true
  }
}

// A read that began before the save may still bring the old text: ask again.
async function onTextSaved() {
  if (readsUnderWay > 0) await refresh()
}

async function correct(change: () => Promise<unknown>) {
  correctionError.value = false
  try {
    await change()
  } catch (err) {
    logger.error('Failed to correct the transcript', err)
    correctionError.value = true
  }
  await refresh() // after a refusal too: it often means that what is shown is out of date
}

const status = computed(() => recording.value?.status ?? null)
const isInProgress = computed(
  () => status.value === 'pending' || status.value === 'processing'
)
const isFailed = computed(() => status.value === 'error')
const isComplete = computed(() => status.value === 'complete')
const { mediaUrl, refused: playbackRefused, renew } = useMediaPlayback(recordingId)

// One retry per failure: renew the ticket, then load again. A second failure shows the message.
let retriedAt = 0
async function onPlayerFailed() {
  if (Date.now() - retriedAt < 30000) {
    playbackRefused.value = true
    return
  }
  retriedAt = Date.now()
  if (await renew()) {
    await nextTick()
    player.value?.reload()
  }
}

// A filter on a speaker that is gone would hide every row (#23667).
watch(speakers, (list) => {
  if (!list.some((s) => s.id === speakerFilter.value)) speakerFilter.value = null
})

async function load() {
  loading.value = true
  error.value = null
  try {
    recording.value = await api.getRecording(recordingId.value)
    // A failed re-run still has the earlier transcript (#23666).
    if (recording.value.status === 'complete' || recording.value.has_transcript) {
      await readTranscript()
      try {
        const waveform = await api.getWaveform(recordingId.value)
        waveformPeaks.value = waveform.peaks ?? []
      } catch (waveErr) {
        // Waveform peaks are an optimisation; playback still works without them.
        logger.warn('Failed to load waveform peaks', waveErr)
      }
    }
  } catch (err) {
    logger.error('Failed to load transcript', err)
    error.value = 'Failed to load this recording.'
  } finally {
    loading.value = false
  }
}

// WaveformPlayer reports playback progress; drives active-segment highlighting.
function onPlaybackProgress(seconds: number) {
  currentTime.value = seconds
}

// SegmentTable requests a seek when a row's timestamp is clicked.
function onSegmentSeek(seconds: number) {
  currentTime.value = seconds
  player.value?.seekTo(seconds)
}

onMounted(load)
</script>

<template>
  <div class="transcript-view">
    <div v-if="loading" class="transcript-state">Loading transcript…</div>

    <div v-else-if="error" class="transcript-state transcript-error">{{ error }}</div>

    <div v-else-if="isInProgress" class="transcript-state transcript-progress">
      <span class="transcript-spinner" aria-hidden="true" />
      <p>Transcription in progress… this view will populate once processing completes.</p>
    </div>

    <div v-else-if="isFailed && !recording?.has_transcript" class="transcript-state transcript-error">
      <p>Transcription failed{{ recording?.failure_reason ? `: ${recording.failure_reason}` : '.' }}</p>
    </div>

    <template v-else-if="isComplete || recording?.has_transcript">
      <p v-if="isFailed" class="transcript-error" role="alert">{{ t('transcriber.rerun.lastRunFailed') }}</p>
      <TranscriptVersions :recording-id="recordingId" @restored="load" />
      <RecordingNotices v-if="recording" :recording="recording" />
      <p v-if="playbackRefused" class="transcript-error" role="alert">{{ t('transcriber.player.refused') }}</p>
      <VideoPlayer
        v-if="mediaUrl && recording?.has_video"
        ref="player"
        class="transcript-player"
        :video-url="mediaUrl"
        @failed="onPlayerFailed"
        @seek="onPlaybackProgress"
      />
      <WaveformPlayer
        v-else-if="mediaUrl"
        ref="player"
        class="transcript-player"
        :audio-url="mediaUrl"
        @failed="onPlayerFailed"
        :peaks="waveformPeaks"
        @seek="onPlaybackProgress"
      />
      <SpeakersPanel
        v-if="recording && speakers.length"
        :project-id="recording.project_id"
        :speakers="speakers"
        @changed="refresh"
      />
      <SpeakerSuggestions
        v-if="speakers.length"
        :recording-id="recordingId"
        :speakers="speakers"
        :segments="segments"
        @changed="refresh"
        @seek="onSegmentSeek"
      />
      <button v-if="segments.length && !showAi" type="button" class="btn btn-sm" @click="showAi = true">
        {{ t('transcriber.ai.title') }}
      </button>
      <AiAnalysisPanel
        v-if="showAi"
        :recording-id="recordingId"
        :filename="recording?.filename ?? ''"
        :segments="segments"
        :speakers="speakers"
        :open="showAi"
        @close="showAi = false"
        @seek="onSegmentSeek"
      />
      <div v-if="segments.length" class="transcript-filters">
        <input v-model="query" type="search" :aria-label="t('transcriber.filter.search')" :placeholder="t('transcriber.filter.search')" />
        <select v-model="speakerFilter" :aria-label="t('transcriber.filter.speaker')">
          <option :value="null">{{ t('transcriber.filter.allSpeakers') }}</option>
          <option v-for="speaker in speakers" :key="speaker.id" :value="speaker.id">{{ speaker.display_name }}</option>
        </select>
      </div>
      <p v-if="correctionError" class="transcript-error" role="alert">{{ t('transcriber.correct.failed') }}</p>
      <p v-if="refreshError" class="transcript-error" role="alert">{{ t('transcriber.correct.refreshFailed') }}</p>
      <SegmentTable
        v-if="segments.length"
        :segments="filtered"
        :order="segmentOrder"
        :speakers="speakers"
        :current-time="currentTime"
        @seek="onSegmentSeek"
        @saved="onTextSaved"
        @reassign="(id, speaker) => correct(() => api.setSegmentSpeaker(id, speaker))"
        @split="(id, position) => correct(() => api.splitSegment(id, position))"
        @join="(first, second) => correct(() => api.joinSegments(first, second))"
      />
      <div v-if="segments.length && !filtered.length" class="transcript-state">{{ t('transcriber.filter.noMatch') }}</div>
      <div v-if="!segments.length" class="transcript-state">No transcript segments were produced for this recording.</div>
    </template>
  </div>
</template>

<style scoped>
.transcript-view {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  padding: 1rem;
}

.transcript-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}

.transcript-player {
  margin-bottom: 0.5rem;
}

.transcript-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.75rem;
  padding: 2rem;
  color: var(--text-secondary);
  text-align: center;
}

.transcript-error {
  color: var(--color-danger);
}

.transcript-spinner {
  width: 1.5rem;
  height: 1.5rem;
  border: 2px solid var(--color-primary-light);
  border-top-color: var(--color-primary);
  border-radius: 50%;
  animation: transcript-spin 0.8s linear infinite;
}

@keyframes transcript-spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
