<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<script setup lang="ts">
import { BaseButton, httpErrorFrom, saveBlob } from '@autobot/ui'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { SUPPORTED_LOCALES } from '@/i18n'
import { useAiAnalysis, type AiAnalysisAction } from '@/composables/transcriber/useAiAnalysis'
import { useTranscriberApi, type Segment, type Speaker, type StoredAnalysis } from '@/composables/transcriber/useTranscriberApi'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{
  recordingId: number
  filename: string
  segments: Segment[]
  speakers?: Speaker[]
  open: boolean
}>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'seek', seconds: number): void }>()

const logger = createLogger('AiAnalysisPanel')

/** Seconds as HH:MM:SS, the form transcript lines and analyses use. */
function formatClock(seconds: number): string {
  const whole = Math.floor(seconds)
  const parts = [Math.floor(whole / 3600), Math.floor((whole % 3600) / 60), whole % 60]
  return parts.map((n) => String(n).padStart(2, '0')).join(':')
}
const { t, locale } = useI18n()
const api = useTranscriberApi()
const customQuestion = ref('')
const language = ref('')
const stored = ref<StoredAnalysis[]>([])
const { streaming, content, activeAction, progress, missing, failure, ask, show, abort } = useAiAnalysis(props.recordingId)
const exportFailed = ref(false)

const ACTIONS = [
  { key: 'summarize', label: 'transcriber.ai.summarize' },
  { key: 'key_facts', label: 'transcriber.ai.keyFacts' },
  { key: 'protocol', label: 'transcriber.ai.protocol' },
] as const

const languages = computed(() => {
  const names = new Intl.DisplayNames([locale.value], { type: 'language' })
  return SUPPORTED_LOCALES.map((code) => ({ code, name: names.of(code) ?? code }))
})
const saved = computed(() => stored.value.find((row) => row.action === (activeAction.value || 'summarize')))
const shown = computed(() => content.value || (activeAction.value === 'custom' ? '' : saved.value?.content) || '')
const gaps = computed(() => (content.value ? missing.value : (saved.value?.missing ?? [])))
const gapText = computed(() => gaps.value.map(([a, b]) => `${formatClock(a)}-${formatClock(b)}`).join(', '))

// An export writes the stored result, so it is offered only while that is what the panel shows.
const storedIsCurrent = ref(true)
const canExport = computed(
  () => !!saved.value && !streaming.value && !(content.value && (failure.value || !storedIsCurrent.value)),
)

const storedActions = computed(() => ACTIONS.filter((a) => stored.value.some((row) => row.action === a.key)))

// A time that is the start of a segment becomes a link to it; anything else stays text.
const pieces = computed(() => {
  const starts = new Map(props.segments.map((s) => [formatClock(s.start_time), s.start_time]))
  return shown.value.split(/(\d{2}:\d{2}:\d{2})/).map((value) => ({ value, start: starts.get(value) }))
})

async function loadStored() {
  try {
    stored.value = await api.getAnalyses(props.recordingId)
    storedIsCurrent.value = true
  } catch (err) {
    logger.error('Failed to load stored analyses', err)
  }
}

async function handleAsk(action: AiAnalysisAction) {
  const question = action === 'custom' ? customQuestion.value : undefined
  storedIsCurrent.value = false
  await ask({ action, customQuestion: question, language: language.value || undefined })
  await loadStored()
}

function askQuestion() {
  if (!streaming.value && customQuestion.value.trim()) return handleAsk('custom')
}

async function exportSaved(format: 'docx' | 'pdf', includeTranscript: boolean) {
  if (!saved.value) return
  exportFailed.value = false
  try {
    const options = { summary: saved.value.action, include_transcript: includeTranscript }
    const resp = await api.exportRecording(props.recordingId, format, options)
    if (!resp.ok) throw await httpErrorFrom(resp)
    saveBlob(await resp.blob(), `${props.filename}.${format}`)
  } catch (err) {
    logger.error('Summary export failed', err)
    exportFailed.value = true
  }
}

// A correction or a new speaker name changes what a stored result says about itself (outdated).
watch(
  () => [
    ...props.segments.map((s) => `${s.speaker_id}:${s.text}`),
    ...(props.speakers ?? []).map((s) => `${s.id}=${s.display_name}`),
  ].join('\n'),
  loadStored,
)
onMounted(loadStored)
onUnmounted(abort)
</script>

<template>
  <div v-if="open" class="ai-panel flex flex-col gap-2">
    <div class="flex justify-between">
      <span>{{ t('transcriber.ai.title') }}</span>
      <BaseButton variant="ghost" size="sm" class="ai-close" :aria-label="t('transcriber.ai.close')" @click="emit('close')">✕</BaseButton>
    </div>
    <div class="flex flex-wrap gap-2">
      <BaseButton v-for="a in ACTIONS" :key="a.key" variant="outline" size="sm" :disabled="streaming" @click="handleAsk(a.key)">
        {{ t(a.label) }}
      </BaseButton>
      <select v-model="language" :aria-label="t('transcriber.ai.language')">
        <option value="">{{ t('transcriber.ai.meetingLanguage') }}</option>
        <option v-for="item in languages" :key="item.code" :value="item.code">{{ item.name }}</option>
      </select>
    </div>
    <div class="flex flex-wrap gap-2">
      <input
        v-model="customQuestion"
        class="input"
        :placeholder="t('transcriber.ai.question')"
        :aria-label="t('transcriber.ai.question')"
        @keydown.enter="askQuestion"
      />
      <BaseButton variant="outline" size="sm" :disabled="streaming || !customQuestion.trim()" @click="askQuestion">
        {{ t('transcriber.ai.ask') }}
      </BaseButton>
    </div>
    <div v-if="storedActions.length" class="ai-saved flex flex-wrap gap-2">
      <span>{{ t('transcriber.ai.saved') }}</span>
      <BaseButton v-for="a in storedActions" :key="a.key" variant="outline" size="sm" :disabled="streaming" @click="show(a.key)">
        {{ t(a.label) }}
      </BaseButton>
    </div>
    <p v-if="failure" class="ai-warning text-autobot-error" role="alert">
      {{ t(failure.code === 'chat_budget_exhausted' ? 'transcriber.ai.budgetReached' : content ? 'transcriber.ai.cutOff' : 'transcriber.ai.failed') }}
    </p>
    <p v-if="exportFailed" class="ai-warning text-autobot-error" role="alert">{{ t('transcriber.ai.exportFailed') }}</p>
    <p v-if="streaming && progress" role="status">{{ t('transcriber.ai.progress', { done: Math.min(progress.done + 1, progress.total), total: progress.total }) }}</p>
    <p v-if="gaps.length" class="ai-warning text-autobot-error" role="alert">{{ t('transcriber.ai.missing', { ranges: gapText }) }}</p>
    <p v-if="saved?.outdated && !streaming" class="ai-warning text-autobot-error" role="status">{{ t('transcriber.ai.outdated') }}</p>
    <span v-if="streaming" class="ai-streaming-cursor">▌</span>
    <pre v-if="shown" class="ai-result whitespace-pre-wrap"><template v-for="(piece, i) in pieces" :key="i"><BaseButton
      v-if="piece.start !== undefined" variant="link" size="sm" class="ai-seek"
      @click="emit('seek', piece.start)">{{ piece.value }}</BaseButton><template v-else>{{ piece.value }}</template></template></pre>
    <span v-else-if="!streaming" class="ai-empty">{{ t('transcriber.ai.empty') }}</span>
    <div v-if="canExport" class="flex flex-wrap gap-2">
      <BaseButton variant="outline" size="sm" @click="exportSaved('docx', false)">{{ t('transcriber.ai.exportDocx') }}</BaseButton>
      <BaseButton variant="outline" size="sm" @click="exportSaved('pdf', false)">{{ t('transcriber.ai.exportPdf') }}</BaseButton>
      <BaseButton variant="outline" size="sm" @click="exportSaved('docx', true)">{{ t('transcriber.ai.exportWithTranscript') }}</BaseButton>
    </div>
  </div>
</template>

<style scoped>
/* A time in the analysis is a word of its line: no button box, font or line height of its own. */
.ai-result :deep(.ai-seek) {
  display: inline;
  padding: 0;
  border: 0;
  font: inherit;
  line-height: inherit;
  vertical-align: baseline;
}
</style>
