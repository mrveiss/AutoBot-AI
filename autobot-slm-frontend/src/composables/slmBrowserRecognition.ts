// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The browser's own speech recognition, which may send the recording to the browser maker (#24114).
 * Only `useSlmSpeechInput` calls this, and only when the person chose it.
 */

interface RecognitionResult {
  readonly isFinal: boolean
  readonly [index: number]: { readonly transcript: string }
}

interface RecognitionEvent {
  readonly resultIndex: number
  readonly results: { readonly length: number; readonly [index: number]: RecognitionResult }
}

interface RecognitionInstance {
  continuous: boolean
  interimResults: boolean
  lang: string
  onstart: (() => void) | null
  onresult: ((event: RecognitionEvent) => void) | null
  onend: (() => void) | null
  onerror: ((event: { readonly error: string }) => void) | null
  start(): void
  stop(): void
  abort(): void
}

type RecognitionConstructor = new () => RecognitionInstance

export interface BrowserRecognitionEvents {
  started: () => void
  heard: (text: string) => void
  /** Recognition is over, with or without a result. */
  ended: () => void
  failed: (code: string) => void
}

export interface BrowserRecognition {
  stop: () => void
  /** Drop the recognition; no event follows. */
  abort: () => void
}

function transcriptOf(event: RecognitionEvent): string {
  let interim = ''
  let final = ''
  for (let i = event.resultIndex; i < event.results.length; i++) {
    const part = event.results[i][0].transcript
    if (event.results[i].isFinal) final += part
    else interim += part
  }
  return final || interim
}

/** Start listening, or return null when this browser has no recogniser. */
export function startBrowserRecognition(language: string, events: BrowserRecognitionEvents): BrowserRecognition | null {
  const host = window as unknown as Record<string, RecognitionConstructor | undefined>
  const Recognition = host.SpeechRecognition || host.webkitSpeechRecognition
  if (!Recognition) return null

  const recognition = new Recognition()
  recognition.continuous = false
  recognition.interimResults = true
  recognition.lang = language
  recognition.onstart = events.started
  recognition.onresult = (event) => events.heard(transcriptOf(event))
  recognition.onend = events.ended
  recognition.onerror = (event) => events.failed(event.error)
  recognition.start()

  return {
    stop: () => recognition.stop(),
    abort: () => {
      recognition.onstart = recognition.onresult = recognition.onend = recognition.onerror = null
      recognition.abort()
    },
  }
}
