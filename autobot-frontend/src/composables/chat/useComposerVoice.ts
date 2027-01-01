// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * One-message voice dictation for the composer, moved out of ChatInput.vue (#18243). The transcript replaces the
 * draft. AutoBot's own recognition is used, and the browser's only when the user has chosen it (#20094), which
 * then also shows the words while they are spoken. Voice conversation is a separate stack (`useVoiceConversation`).
 */
import { getCurrentScope, onScopeDispose, ref, watch, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useToast } from '@autobot/ui'
import { createLogger } from '@/utils/debugUtils'
import {
  browserLanguageTag, browserRecogniser, browserSpeechOffline, browserSpeechPermitted, type Recognition, type SpeechResultEvent,
} from '@/composables/browserSpeech'
import { canRecord, isMicRefusal, maxUtteranceMinutes, recordUtterance, transcribeSpeech } from '@/composables/localSpeech'
import { canOpenMic } from '@/composables/micCapture'
import { usePreferences } from '@/composables/usePreferences'

const logger = createLogger('useComposerVoice')

/** What a running dictation reports, whichever engine it uses. */
interface DictationEvents {
  started: () => void
  limitReached: () => void
  /** Recorded; the words are being worked out. */
  transcribing: () => void
  heard: (text: string) => void
  ended: () => void
  /** It ended without a transcript; the messages say why, when there is something to say. */
  failed: (messageKeys: string[], tone?: 'info' | 'error') => void
  /** The browser's recogniser has no network. */
  offline: () => void
}

interface Dictation {
  engine: 'browser' | 'local'
  start: () => void
  /** End the utterance; a final transcript may still arrive before `ended`. */
  stop: () => void
  /** End for good: nothing is delivered afterwards. */
  abort: () => void
}

const transcriptOf = (event: SpeechResultEvent): string =>
  Array.from(event.results as unknown as SpeechRecognitionResult[]).map((r) => r[0].transcript as string).join('')

function browserDictation(rec: Recognition, language: string, on: DictationEvents): Dictation {
  rec.continuous = false
  rec.interimResults = true
  rec.lang = browserLanguageTag(language)
  rec.onstart = on.started
  rec.onresult = (event) => on.heard(transcriptOf(event))
  rec.onend = on.ended
  rec.onerror = (event) => {
    logger.error('Voice recognition error:', event.error)
    if (event.error === 'network') return on.offline()
    on.failed(event.error === 'not-allowed' ? ['chat.input.micDenied'] : [])
  }
  return { engine: 'browser', start: () => rec.start(), stop: () => rec.stop(), abort: () => rec.abort() }
}

function localDictation(language: string, on: DictationEvents): Dictation {
  const request = new AbortController()

  async function transcribe(audio: Blob | null): Promise<void> {
    if (!audio) return on.ended()
    on.transcribing()
    try {
      const { text, notice } = await transcribeSpeech(audio, language, request.signal)
      // A toast carries no link, so it says where a recording the server kept is found.
      const kept = notice?.recordingId ? ['chat.input.recordingKept'] : []
      if (notice) return on.failed([notice.messageKey, ...kept], notice.tone)
      if (text) on.heard(text)
      on.ended()
    } catch (err) {
      logger.error('Dictation could not be transcribed:', err)
      on.failed(['chat.voice.session.transcriptionFailed'])
    }
  }

  let recording: ReturnType<typeof recordUtterance> | null = null
  return {
    engine: 'local',
    start: () => {
      recording = recordUtterance({
        started: on.started,
        limitReached: on.limitReached,
        finished: (audio) => void transcribe(audio),
        failed: (error) => {
          logger.error('Microphone could not be opened:', error)
          on.failed([isMicRefusal(error) ? 'chat.input.micDenied' : 'chat.voice.session.micInitFailed'])
        },
      })
    },
    stop: () => recording?.finish(),
    abort: () => {
      recording?.cancel()
      request.abort()
    },
  }
}

export function useComposerVoice(messageText: Ref<string>) {
  const { t } = useI18n()
  const { showToast } = useToast()
  const isVoiceRecording = ref(false) // until the words are there: sending waits for them
  const isTranscribing = ref(false)
  let dictation: Dictation | null = null // internal, not reactive
  let stopping = false // stop() was asked for and the end has not come yet

  function clear(): void {
    isVoiceRecording.value = false
    isTranscribing.value = false
    dictation = null
    stopping = false
  }

  /** Events act only for the dictation that is current: a late one of an older dictation is dropped. */
  function eventsFor(current: () => boolean): DictationEvents {
    return {
      started: () => { if (current()) isVoiceRecording.value = true },
      limitReached: () => {
        if (!current()) return
        stopping = true // it ends by itself, as after a press
        showToast(t('chat.voice.recordingLimit', { minutes: maxUtteranceMinutes() }), 'info')
      },
      transcribing: () => { if (current()) isTranscribing.value = true },
      heard: (text) => { if (current()) messageText.value = text },
      ended: () => { if (current()) clear() },
      failed: (messageKeys, tone = 'error') => {
        if (!current()) return
        clear()
        if (messageKeys.length > 0) showToast(messageKeys.map((key) => t(key)).join(' '), tone)
      },
      offline: () => {
        if (!current()) return
        const spoken = stopping
        clear()
        browserSpeechOffline()
        // Already stopped: the words are lost, and the microphone does not open again without a press.
        if (spoken) showToast(t('chat.voice.session.transcriptionFailed'), 'error')
        else startVoiceRecording() // goes on with AutoBot's own recognition
      },
    }
  }

  /** Why this page cannot record for AutoBot's own recognition, in the user's language; null when it can. */
  function recordingObstacle(): string | null {
    if (!canOpenMic()) {
      return t('chat.voice.micUnavailable', { mode: t('chat.input.voiceInput'), origin: window.location.origin })
    }
    return canRecord() ? null : t('chat.input.voiceUnsupported')
  }

  function startVoiceRecording(): void {
    const recogniser = browserRecogniser()
    const obstacle = recogniser ? null : recordingObstacle()
    if (obstacle) {
      showToast(obstacle, 'warning')
      return
    }
    const language = usePreferences().language.value
    const events = eventsFor(() => dictation === started)
    const started: Dictation = recogniser
      ? browserDictation(recogniser, language, events)
      : localDictation(language, events)
    dictation = started
    try {
      started.start()
    } catch (err) {
      // a throwing start() must not leave a dead recogniser behind: the next toggle has to start again
      logger.error('Voice recognition failed to start:', err)
      clear()
      showToast(t('chat.input.micDenied'), 'error')
    }
  }

  /** Ends the dictation for good: cleared first, so its late callbacks are dropped. */
  function abortDictation(): void {
    const running = dictation
    clear()
    running?.abort()
  }

  function stopVoiceRecording(): void {
    // The flag stays up until the end is reported: a final transcript can still come, so a send in the gap would race it.
    stopping = true
    dictation?.stop()
  }

  // A dictation exists from start() until its end, which is wider than `isVoiceRecording` (false until the
  // microphone is open): a toggle in that gap stops, it never starts a second one; a toggle after stop() aborts.
  const toggleVoiceInput = (): void => {
    if (stopping) {
      // The composer is given back at once; words still being worked out are lost, so that is said.
      if (isTranscribing.value) showToast(t('chat.input.dictationCancelled'), 'info')
      abortDictation()
    } else if (dictation) {
      stopVoiceRecording()
    } else {
      startVoiceRecording()
    }
  }

  // #20094, #24219: the browser's engine was withdrawn while it was listening
  watch(browserSpeechPermitted, (permitted) => {
    if (!permitted && dictation?.engine === 'browser') abortDictation()
  }, { flush: 'sync' }) // at once: a choice given back within the same step would otherwise pass unseen

  // Leaving the composer ends capture for good, so no final result is delivered afterwards.
  if (getCurrentScope()) onScopeDispose(abortDictation)

  return { isVoiceRecording, isTranscribing, toggleVoiceInput }
}
