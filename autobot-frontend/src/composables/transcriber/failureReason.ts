// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Why a recording failed, in the reader's language. `failure_reason` is server text and is never shown:
 * `failure_stage` says what happened, as an exception's class name or a fixed stage of the backend.
 */

export const STAGE_KEYS: Readonly<Record<string, string>> = {
  DiskReserveError: 'transcriber.failure.diskFull',
  DecodingStalledError: 'transcriber.failure.decodingStalled',
  FFmpegTimeoutError: 'transcriber.failure.decodingStalled',
  SpeechModelStalledError: 'transcriber.failure.modelStalled',
  TranscriptionEngineHung: 'transcriber.failure.engineHung',
  TranscriptionUnavailableError: 'transcriber.failure.noProvider',
  UndecodableAudioError: 'transcriber.failure.undecodable',
  Abandoned: 'transcriber.failure.stopped',
  KnowledgeBase: 'transcriber.kbPush.handoverFailed',
  QueueUnavailable: 'transcriber.rerun.queueUnavailable',
  Cancelled: 'transcriber.rerun.cancelled',
}

/** The one stage with several reasons; these are told apart by the backend's exact wording. */
export const KNOWLEDGE_BASE_REASON_KEYS: Readonly<Record<string, string>> = {
  'The knowledge base kept an earlier, nearly identical text, so this version was not added. Remove or edit the earlier entry, then push again.':
    'transcriber.kbPush.similarKept',
}

/** Why nothing was recognised, when the backend's reason ends in "[code]": the texts are those of single turns. */
export const RECOGNITION_CODES: readonly string[] = [
  'not_configured',
  'no_speech_detected',
  'language_undecided',
  'language_not_supported',
  'language_not_set',
  'provider_unavailable',
  'provider_failed',
]

// Own keys only: a stage is server text, and "constructor" is not one. (`Object.hasOwn` is past this build's lib.)
const has = (map: object, key: string) => Object.prototype.hasOwnProperty.call(map, key)

export function failureKey(recording: { failure_stage?: string | null; failure_reason?: string | null }): string {
  const { failure_stage: stage, failure_reason: reason } = recording
  if (stage === 'KnowledgeBase' && reason && has(KNOWLEDGE_BASE_REASON_KEYS, reason)) {
    return KNOWLEDGE_BASE_REASON_KEYS[reason]
  }
  if (stage === 'TranscriptionUnavailableError') {
    const code = reason?.match(/\[(\w+)\]$/)?.[1]
    if (code && RECOGNITION_CODES.indexOf(code) >= 0) return `transcriber.notices.unrecognisedReason.${code}`
  }
  return stage && has(STAGE_KEYS, stage) ? STAGE_KEYS[stage] : 'transcriber.view.failed'
}
