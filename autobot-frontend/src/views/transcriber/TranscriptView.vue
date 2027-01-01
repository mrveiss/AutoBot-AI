<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<script setup lang="ts">
import { ref, computed, markRaw, nextTick, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import AiAnalysisPanel from '@/components/transcriber/AiAnalysisPanel.vue'
import WaveformPlayer from '@/components/transcriber/WaveformPlayer.vue'
import VideoPlayer from '@/components/transcriber/VideoPlayer.vue'
import SegmentTable from '@/components/transcriber/SegmentTable.vue'
import ExportMenu from '@/components/transcriber/ExportMenu.vue'
import KbPushButton from '@/components/transcriber/KbPushButton.vue'
import RerunDialog from '@/components/transcriber/RerunDialog.vue'
import ProcessingProgress from '@/components/transcriber/ProcessingProgress.vue'
import RecordingNotices from '@/components/transcriber/RecordingNotices.vue'
import TranscriptVersions from '@/components/transcriber/TranscriptVersions.vue'
import SpeakersPanel from '@/components/transcriber/SpeakersPanel.vue'
import SpeakerSuggestions from '@/components/transcriber/SpeakerSuggestions.vue'
import UnsavedTextDialog from '@/components/transcriber/UnsavedTextDialog.vue'
import { BaseBadge, BaseButton, PageHeader, isHttpError } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import {
  useTranscriberApi,
  type Recording,
  type Segment,
  type Speaker,
} from '@/composables/transcriber/useTranscriberApi'
import type { PlaybackClock } from '@/composables/transcriber/segmentEditing'
import { useMediaPlayback } from '@/composables/transcriber/useMediaPlayback'
import { failureKey } from '@/composables/transcriber/failureReason'
import { useDockHeight } from '@/composables/transcriber/useDockHeight'
import { useRunPolling } from '@/composables/transcriber/useRunPolling'
import { useUnsavedGuard } from '@/composables/transcriber/useUnsavedGuard'
import { useTranscriberStore } from '@/stores/transcriber/useTranscriberStore'
import { createLogger } from '@/utils/debugUtils'
import { formatDuration } from '@/utils/formatHelpers'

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
// One object for good: the page and the table are not rendered again at every step of the player.
const playback: PlaybackClock = markRaw({ time: currentTime })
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
const table = ref<InstanceType<typeof SegmentTable> | null>(null)
const { asking, answer, mayDiscard } = useUnsavedGuard(table)
const correctionError = ref('')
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
  recording.value = transcript.recording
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
  correctionError.value = ''
  try {
    await change()
  } catch (err) {
    logger.error('Failed to correct the transcript', err)
    const changed = isHttpError(err) && err.code === 'changed'
    correctionError.value = t(changed ? 'transcriber.correct.changedElsewhere' : 'transcriber.correct.failed')
  }
  await refresh() // after a refusal too: it often means that what is shown is out of date
}

const status = computed(() => recording.value?.status ?? null)
const isInProgress = computed(
  () => status.value === 'pending' || status.value === 'processing'
)
// A run over a recording that has a transcript: the earlier one stays readable until the new one is there (#23666).
const isRunningAgain = computed(() => isInProgress.value && !!recording.value?.has_transcript)
const isFailed = computed(() => status.value === 'error')
const isComplete = computed(() => status.value === 'complete')
const statusVariant = computed(() => (isComplete.value ? 'success' : isFailed.value ? 'error' : 'warning'))
const failureText = computed(() => t(failureKey(recording.value ?? {})))
const rerunTarget = ref<Recording | null>(null)
const { mediaUrl, refused: playbackRefused, renew } = useMediaPlayback(recordingId)
const dock = ref<HTMLElement | null>(null)
const dockHeight = useDockHeight(dock)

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

// The text the user chose to give up belongs to the version that is no longer shown.
const replacing = ref(false)
const readingRestored = ref(false)
const isLocked = computed(() => isRunningAgain.value || replacing.value || readingRestored.value)
async function onRestored() {
  readingRestored.value = true
  table.value?.discardAll()
  await refresh() // reports its own failure
  readingRestored.value = false
}

// After a push: the recording may no longer carry the failure of its background run (#23731).
async function onPushed() {
  try {
    recording.value = await api.getRecording(recordingId.value)
  } catch (err) {
    logger.warn('Failed to read the recording after the push', err)
  }
}

const endedRuns = ref(0)
async function pollRun() {
  try {
    const fresh = await api.getRecording(recordingId.value)
    if (fresh.status === 'pending' || fresh.status === 'processing') {
      recording.value = fresh
      return
    }
    // In place when a transcript is on the page, so that the player and anything typed stay.
    if (isRunningAgain.value) await refresh()
    else await load()
    endedRuns.value += 1
  } catch (err) {
    logger.warn('Failed to ask how the run is going', err)
  }
}
// The progress stream reports changes; polling stands in while it delivers nothing.
const streamLive = ref(false)
watch(isInProgress, (running) => {
  if (!running) streamLive.value = false
})
useRunPolling(computed(() => isInProgress.value && !streamLive.value), pollRun)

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
    error.value = t('transcriber.view.loadFailed')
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
  <div class="transcript-view" :style="{ '--player-dock-height': `${dockHeight}px` }">
    <PageHeader v-if="recording && !loading && !error" class="transcript-header">
      <template #title>
        <span class="transcript-title block whitespace-normal break-all">{{ recording.filename }}</span>
      </template>
      <template #breadcrumb>
        <RouterLink
          class="transcript-back text-sm underline"
          :to="{ name: 'transcriber-project-detail', params: { projectId: String(recording.project_id) } }"
        >
          {{ t('transcriber.view.backToProject') }}
        </RouterLink>
      </template>
      <template #subtitle>
        <span class="flex flex-wrap items-center gap-2 whitespace-normal">
          <BaseBadge :variant="statusVariant" size="sm">{{ t(`transcriber.project.status.${recording.status}`) }}</BaseBadge>
          <span v-if="recording.duration" class="font-mono">{{ formatDuration(recording.duration, { style: 'clock' }) }}</span>
          <span v-if="speakers.length">{{ t('transcriber.view.speakerCount', { count: speakers.length }) }}</span>
        </span>
      </template>
    </PageHeader>

    <ProcessingProgress
      v-if="isInProgress"
      :key="recordingId"
      :recording-id="recordingId"
      class="justify-center"
      @changed="pollRun"
      @live="streamLive = $event"
    />

    <div v-if="loading" class="transcript-state">{{ t('transcriber.view.loading') }}</div>

    <div v-else-if="error" class="transcript-state transcript-error">{{ error }}</div>

    <div v-else-if="isInProgress && !isRunningAgain" class="transcript-state transcript-progress">
      <p>{{ t('transcriber.view.inProgress') }}</p>
    </div>

    <div v-else-if="isFailed && !recording?.has_transcript" class="transcript-state transcript-error">
      <p>{{ failureText }}</p>
      <BaseButton class="transcript-rerun" variant="outline" size="sm" @click="rerunTarget = recording">
        {{ t('transcriber.rerun.action') }}
      </BaseButton>
    </div>

    <template v-else-if="isComplete || recording?.has_transcript">
      <p v-if="isFailed" class="transcript-error" role="alert">{{ t('transcriber.rerun.lastRunFailed') }}</p>
      <p v-if="isRunningAgain" class="transcript-running" role="status">{{ t('transcriber.view.runningAgain') }}</p>
      <fieldset class="transcript-controls m-0 min-w-0 border-0 p-0" :disabled="isLocked">
        <TranscriptVersions
          :recording-id="recordingId"
          :revision="endedRuns"
          :may-replace="mayDiscard"
          @restored="onRestored"
          @replacing="replacing = $event"
        />
      </fieldset>
      <RecordingNotices v-if="recording" :recording="recording" />
      <div v-if="recording && segments.length && !isRunningAgain" class="transcript-actions flex flex-wrap items-start gap-3">
        <KbPushButton
          :key="recordingId"
          :recording-id="recordingId"
          :add-failed="recording.failure_stage === 'KnowledgeBase'"
          :failure-reason="recording.failure_reason"
          @pushed="onPushed"
        />
        <ExportMenu :recording-id="recordingId" :filename="recording.filename" />
      </div>
      <p v-if="playbackRefused" class="transcript-error" role="alert">{{ t('transcriber.player.refused') }}</p>
      <!-- Stays at the top while the transcript scrolls under it (#23668). -->
      <div v-if="mediaUrl" ref="dock" class="transcript-player-dock sticky top-0 z-(--z-10) rounded-lg border border-autobot-border bg-autobot-bg-elevated p-2">
        <VideoPlayer
          v-if="recording?.has_video"
          ref="player"
          :video-url="mediaUrl"
          @failed="onPlayerFailed"
          @seek="onPlaybackProgress"
        />
        <WaveformPlayer
          v-else
          ref="player"
          :audio-url="mediaUrl"
          @failed="onPlayerFailed"
          :peaks="waveformPeaks"
          @seek="onPlaybackProgress"
        />
      </div>
      <!-- A disabled fieldset keeps a name that is being typed, where taking the panel away would drop it. -->
      <fieldset v-if="recording && speakers.length" class="transcript-controls m-0 min-w-0 border-0 p-0" :disabled="isLocked">
        <SpeakersPanel class="rounded-lg border border-autobot-border bg-autobot-bg-elevated p-4" :project-id="recording.project_id" :speakers="speakers" @changed="refresh" />
        <SpeakerSuggestions
          :recording-id="recordingId"
          :speakers="speakers"
          :segments="segments"
          @changed="refresh"
          @seek="onSegmentSeek"
        />
      </fieldset>
      <BaseButton v-if="segments.length && !showAi" class="ai-open self-start" variant="outline" size="sm" @click="showAi = true">
        {{ t('transcriber.ai.title') }}
      </BaseButton>
      <AiAnalysisPanel
        v-if="showAi"
        class="rounded-lg border border-autobot-border bg-autobot-bg-elevated p-4"
        :recording-id="recordingId"
        :filename="recording?.filename ?? ''"
        :segments="segments"
        :speakers="speakers"
        :open="showAi"
        @close="showAi = false"
        @seek="onSegmentSeek"
      />
      <div v-if="segments.length" class="transcript-filters flex flex-wrap gap-2 [&>*]:min-w-0 [&>*]:flex-1 [&>*]:basis-40 [&>*]:rounded [&>*]:border [&>*]:border-autobot-border [&>*]:bg-autobot-bg-input [&>*]:p-2">
        <input v-model="query" type="search" :aria-label="t('transcriber.filter.search')" :placeholder="t('transcriber.filter.search')" />
        <select v-model="speakerFilter" :aria-label="t('transcriber.filter.speaker')">
          <option :value="null">{{ t('transcriber.filter.allSpeakers') }}</option>
          <option v-for="speaker in speakers" :key="speaker.id" :value="speaker.id">{{ speaker.display_name }}</option>
        </select>
      </div>
      <p v-if="correctionError" class="transcript-error" role="alert">{{ correctionError }}</p>
      <p v-if="refreshError" class="transcript-error" role="alert">{{ t('transcriber.correct.refreshFailed') }}</p>
      <SegmentTable
        ref="table"
        class="rounded-lg border border-autobot-border bg-autobot-bg-elevated"
        :segments="filtered"
        :order="segmentOrder"
        :speakers="speakers"
        :playback="playback"
        :locked="isLocked"
        @seek="onSegmentSeek"
        @saved="onTextSaved"
        @renamed="refresh"
        @outdated="refresh"
        @reassign="(id, speaker) => correct(() => api.setSegmentSpeaker(id, speaker))"
        @split="(id, position, text) => correct(() => api.splitSegment(id, position, text))"
        @join="(first, second) => correct(() => api.joinSegments(first, second))"
      />
      <div v-if="segments.length && !filtered.length" class="transcript-state">{{ t('transcriber.filter.noMatch') }}</div>
      <div v-if="!segments.length" class="transcript-state">{{ t('transcriber.view.noSegments') }}</div>
    </template>
    <RerunDialog :recording="rerunTarget" @close="rerunTarget = null" @queued="load" />
    <UnsavedTextDialog :texts="asking" @answer="answer" />
  </div>
</template>

<style scoped>
.transcript-view {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  padding: 1rem;
  min-width: 0;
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
  color: var(--alert-text);
}

/* Tabbing backwards scrolls a row into view: it stops below the player, not under it. */
.transcript-view :deep(:is(.segment-table, .speakers-panel, .speaker-suggestions, .ai-panel) *) {
  scroll-margin-top: calc(var(--player-dock-height, 0px) + 0.5rem);
}
</style>
