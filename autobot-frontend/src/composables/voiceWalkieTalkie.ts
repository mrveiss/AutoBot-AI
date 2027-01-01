// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Walkie-talkie's own recording (#1329): one utterance, from opening the microphone to its end. What was recorded
// goes to the conversation's recognition.

import type { Ref } from 'vue'
import { canRecord, isMicRefusal, maxUtteranceMinutes, recordUtterance, type UtteranceRecording } from '@/composables/localSpeech'
import type { ConversationState } from '@/composables/useVoiceConversation'
import type { MicMode } from '@/composables/voiceOwnRecognition'
import { createLogger } from '@/utils/debugUtils'
import i18n from '@/i18n'

const logger = createLogger('voiceWalkieTalkie')

export interface WalkieTalkieHooks {
  state: Ref<ConversationState>
  errorMessage: Ref<string>
  currentTranscript: Ref<string>
  micAccessAvailable: Ref<boolean>
  recognise: (audio: Blob) => void
  micContextError: (modeKey: MicMode) => string
  say: (key: string) => string
}

export function createWalkieTalkie(hooks: WalkieTalkieHooks) {
  const { state, errorMessage, currentTranscript, micAccessAvailable } = hooks
  let recording: UtteranceRecording | null = null

  function start(): void {
    if (recording) return // the browser is still asking for the microphone
    if (!micAccessAvailable.value) {
      errorMessage.value = hooks.micContextError('walkieTalkie')
      return
    }
    if (!canRecord()) {
      errorMessage.value = hooks.say('browserUnsupported')
      return
    }
    recording = recordUtterance({
      started: () => {
        state.value = 'listening'
        errorMessage.value = '' // what an earlier turn said is over
        currentTranscript.value = ''
      },
      limitReached: () => {
        errorMessage.value = i18n.global.t('chat.voice.recordingLimit', { minutes: maxUtteranceMinutes() })
      },
      finished: (audio) => {
        recording = null
        if (audio) hooks.recognise(audio)
        else state.value = 'idle'
      },
      failed: (error) => {
        recording = null
        logger.error('Microphone could not be opened:', error)
        errorMessage.value = isMicRefusal(error) ? hooks.micContextError('walkieTalkie') : hooks.say('micInitFailed')
        state.value = 'idle'
      },
    })
  }

  return {
    start,
    /** End the utterance being recorded; false when there is none. */
    finish(): boolean {
      if (!recording) return false
      recording.finish()
      return true
    },
    /** Drop the recording. */
    cancel(): void {
      recording?.cancel()
      recording = null
    },
    /** Test-only: forget the recording without touching it. */
    reset(): void {
      recording = null
    },
  }
}
