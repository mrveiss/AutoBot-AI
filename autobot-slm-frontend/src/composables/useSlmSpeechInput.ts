// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Speech input for the console's Voice Interface tool (#24114).
 *
 * AutoBot's own transcription by default. The browser's recogniser, which may send the recording outside AutoBot,
 * runs only after the person chose it; the choice is kept in this browser. Neither engine is ever a fallback for
 * the other.
 */

import { ref, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  canRecord,
  createLogger,
  DEFAULT_MAX_UTTERANCE_MS,
  getEnvPositiveInt,
  isMicRefusal,
  recordUtterance,
  type UtteranceRecording,
} from '@autobot/ui'
import { autobotApiErrorMessage } from '@/composables/autobotApiError'
import { startBrowserRecognition, type BrowserRecognition } from '@/composables/slmBrowserRecognition'
import { useSlmTranscription } from '@/composables/slmTranscription'

const logger = createLogger('SlmSpeechInput')

export const BROWSER_RECOGNITION_STORAGE_KEY = 'slm-voice-browser-recognition'

const MAX_UTTERANCE_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_MAX_UTTERANCE_MS', DEFAULT_MAX_UTTERANCE_MS)

function readChoice(): boolean {
  try {
    return localStorage.getItem(BROWSER_RECOGNITION_STORAGE_KEY) === 'on'
  } catch {
    return false // storage unavailable: speech stays in AutoBot
  }
}

function storeChoice(on: boolean): void {
  try {
    localStorage.setItem(BROWSER_RECOGNITION_STORAGE_KEY, on ? 'on' : 'off')
  } catch (error) {
    logger.warn('Speech recognition choice not stored', error)
  }
}

export interface SpeechInputOptions {
  language: () => string
  /** One finished utterance. */
  heard: (text: string) => void
  error: Ref<string | null>
  notice: Ref<string | null>
}

export function useSlmSpeechInput({ language, heard, error, notice }: SpeechInputOptions) {
  const { t } = useI18n()
  const transcribe = useSlmTranscription()

  const isListening = ref(false)
  const isTranscribing = ref(false)
  const transcript = ref('')
  const browserChosen = ref(readChoice())

  let recording: UtteranceRecording | null = null
  let browser: BrowserRecognition | null = null
  let upload: AbortController | null = null
  let disposed = false

  function chooseBrowser(on: boolean): void {
    browserChosen.value = on
    storeChoice(on)
  }

  function begin(): void {
    isListening.value = true
  }

  async function send(audio: Blob): Promise<void> {
    const controller = (upload = new AbortController())
    isTranscribing.value = true
    try {
      const result = await transcribe(audio, language(), controller.signal)
      if (disposed) return
      isTranscribing.value = false
      if (result.message) {
        const target = result.message.tone === 'error' ? error : notice
        target.value = t(result.message.key, result.message.params)
        return
      }
      transcript.value = result.text
      heard(result.text)
    } catch (e) {
      if (!disposed) error.value = autobotApiErrorMessage(e, t('tools.admin.voiceSpeech.transcribeFailed'))
    } finally {
      isTranscribing.value = false
    }
  }

  function micFailed(failure: Error): void {
    logger.warn('Microphone failed', failure)
    error.value = isMicRefusal(failure)
      ? t('tools.admin.voiceSpeech.micRefused')
      : t('tools.admin.voiceSpeech.micFailed')
  }

  function over(): void {
    recording = null
    isListening.value = false
  }

  function startRecording(): void {
    if (!canRecord() || !navigator.mediaDevices?.getUserMedia) {
      error.value = t('tools.admin.voiceSpeech.micUnavailable')
      return
    }
    recording = recordUtterance(
      {
        started: begin,
        limitReached: () => {
          const minutes = Math.max(1, Math.round(MAX_UTTERANCE_MS / 60000))
          notice.value = t('tools.admin.voiceSpeech.limitReached', { minutes })
        },
        finished: (audio) => {
          over()
          if (audio) void send(audio)
        },
        failed: (failure) => {
          over()
          micFailed(failure)
        },
      },
      { open: () => navigator.mediaDevices.getUserMedia({ audio: true }), maxMs: MAX_UTTERANCE_MS },
    )
  }

  function endBrowser(): void {
    browser = null
    isListening.value = false
  }

  function startBrowser(): void {
    browser = startBrowserRecognition(language(), {
      started: begin,
      heard: (text) => {
        transcript.value = text
      },
      ended: () => {
        endBrowser()
        if (transcript.value) heard(transcript.value)
      },
      failed: (code) => {
        endBrowser()
        error.value =
          code === 'not-allowed'
            ? t('tools.admin.voiceSpeech.micRefused')
            : t('tools.admin.voiceTool.recognitionError', { error: code })
      },
    })
    if (!browser) error.value = t('tools.admin.voiceTool.recognitionUnsupported')
  }

  /** Listen for one utterance with the chosen engine. */
  function start(): void {
    if (disposed || recording || browser || isTranscribing.value) return
    error.value = null
    notice.value = null
    // Cleared here, not on start: a refused recogniser ends without starting, and the old text is not heard again.
    transcript.value = ''
    if (browserChosen.value) startBrowser()
    else startRecording()
  }

  function stop(): void {
    recording?.finish()
    browser?.stop()
  }

  /** Release the microphone and drop whatever is under way; nothing starts after this. */
  function dispose(): void {
    disposed = true
    recording?.cancel()
    browser?.abort()
    upload?.abort()
  }

  return { isListening, isTranscribing, transcript, browserChosen, chooseBrowser, start, stop, dispose }
}
