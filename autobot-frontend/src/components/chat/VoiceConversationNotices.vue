<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  VoiceConversationNotices -- the voice UI's two notices (#22349), on the kit `BaseAlert`: the error banner, the background transcription notice (#23731) and the
  "Mic access blocked" warning shown when a microphone-dependent mode is selected but the browser blocks
  getUserMedia behind an untrusted certificate (#1059). Presentational; shared by the voice panel and the overlay.
-->
<template>
  <div class="flex flex-col gap-2">
    <SpeechRecognitionNotice v-if="modeUsesRecognitionChoice() && !browserSpeechInUse()" />
    <VoiceWakeStatus />
    <BaseAlert v-if="error" variant="error" size="compact" :message="error" data-testid="voice-error" />
    <BaseAlert
      v-if="languageNotice && modeUsesRecognitionChoice()"
      variant="info"
      size="compact"
      :message="$t(languageNotice.messageKey, { language: languageDisplayName(languageNotice.code, activeLocale()) })"
      data-testid="voice-language"
    />
    <RealtimePriceNotice v-if="error && error === realtimePriceNotice" @follow="$emit('follow-link')" />
    <BaseAlert
      v-for="notice in notices"
      :key="`${notice.messageKey}-${notice.recordingId}`"
      :variant="notice.tone === 'error' ? 'error' : 'info'"
      size="compact"
      dismissible
      :dismiss-label="$t('transcriber.queued.dismiss')"
      data-testid="voice-transcription"
      @dismiss="$emit('dismiss-notice', notice)"
    >
      <p>{{ $t(notice.messageKey) }}</p>
      <RouterLink
        v-if="notice.recordingId !== null"
        class="underline"
        :to="recordingRoute(notice.recordingId)"
        data-testid="voice-recording-link"
        @click="$emit('open-recording')"
      >
        {{ $t('transcriber.queued.open') }}
      </RouterLink>
    </BaseAlert>
    <BaseAlert v-if="showInsecureContext" variant="warning" :title="$t('chat.voice.micBlocked')" data-testid="voice-cert-warning">
      <p>{{ $t('chat.voice.certRequired') }}</p>
      <ol class="flex flex-col gap-1 ps-4 list-decimal">
        <li>{{ $t('chat.voice.certStep1') }}</li>
        <li>
          {{ $t('chat.voice.certStep2Pre') }}
          <code class="px-1 rounded-sm bg-[var(--aui-color-surface-sunken)] font-mono break-all">chrome://flags/#unsafely-treat-insecure-origin-as-secure</code>,
          {{ $t('chat.voice.certStep2Post', { origin }) }}
        </li>
      </ol>
      <!-- Only the browser's own recogniser listens without a trusted certificate (#20094). -->
      <p v-if="browserSpeechInUse()" class="mt-1 text-[var(--aui-color-text-muted)]">{{ $t('chat.voice.walkieTalkieFallback') }}</p>
    </BaseAlert>
  </div>
</template>

<script setup lang="ts">
import { BaseAlert } from '@autobot/ui'
import RealtimePriceNotice from '@/components/chat/RealtimePriceNotice.vue'
import VoiceWakeStatus from '@/components/chat/VoiceWakeStatus.vue'
import { realtimePriceNotice } from '@/composables/realtimePriceNotice'
import SpeechRecognitionNotice from '@/components/speech/SpeechRecognitionNotice.vue'
import { browserSpeechInUse, modeUsesRecognitionChoice } from '@/composables/browserSpeech'
import { recordingRoute, type TranscriptionNotice } from '@/composables/transcriber/queuedTranscription'
import { activeLocale } from '@/i18n'
import { languageNotice } from '@/utils/turnLanguage'
import { languageDisplayName } from '@/utils/languageDisplayName'

defineProps<{
  error: string | null
  showInsecureContext: boolean
  origin: string
  /** Recordings left to the background run, and refused ones (#23731). */
  notices?: TranscriptionNotice[]
}>()
defineEmits<{
  (e: 'dismiss-notice', notice: TranscriptionNotice): void
  (e: 'open-recording'): void
  (e: 'follow-link'): void
}>()
</script>
