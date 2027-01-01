// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * What an audio route says when it has no transcript to give back (#23731): a long recording is left to a
 * background run (202), or it is refused. The user is told in their own language; the server's text is never shown.
 */

import { ownValue } from '@autobot/ui'

/** The 202 body: the recording that will hold the transcript. */
export interface QueuedAnswer {
  recording_id: number
  status: 'queued'
}

export interface TranscriptionNotice {
  tone: 'info' | 'error'
  /** Locale key under `transcriber.queued`. */
  messageKey: string
  /** The recording to link to, when one was saved. */
  recordingId: number | null
}

const REFUSALS: Record<number, string> = {
  422: 'transcriber.queued.unreadable',
  504: 'transcriber.queued.timedOut',
  507: 'transcriber.queued.noSpace',
}

export function isQueuedAnswer(body: unknown): body is QueuedAnswer {
  const answer = body as Partial<QueuedAnswer> | null
  return answer?.status === 'queued' && typeof answer.recording_id === 'number'
}

export function queuedNotice(answer: QueuedAnswer): TranscriptionNotice {
  return { tone: 'info', messageKey: 'transcriber.queued.background', recordingId: answer.recording_id }
}

/** *body* is the parsed refusal, or null when it was not JSON. */
export function refusalNotice(status: number, body: unknown): TranscriptionNotice {
  const detail = (body as { detail?: { code?: unknown; recording_id?: unknown } } | null)?.detail
  if (status === 503 && detail?.code === 'queue_unavailable') {
    const recordingId = typeof detail.recording_id === 'number' ? detail.recording_id : null
    return { tone: 'error', messageKey: 'transcriber.queued.queueUnavailable', recordingId }
  }
  // #20976: a clip that was not to be saved, and is longer than one that can be recognised unsaved.
  if (detail?.code === 'voice.clip_too_long') {
    return { tone: 'error', messageKey: 'transcriber.queued.tooLongUnkept', recordingId: null }
  }
  return { tone: 'error', messageKey: ownValue(REFUSALS, status, 'transcriber.queued.failed'), recordingId: null }
}

/** Where a recording is followed and read, when only its id is known. */
export function recordingRoute(recordingId: number) {
  return { name: 'transcriber-recording', params: { recordingId: String(recordingId) } }
}

/**
 * The notices after *notice*. One that links a recording stays until dismissed, or until the same recording
 * is named again; one without a link stands only until the next answer.
 */
export function withNotice(notices: TranscriptionNotice[], notice: TranscriptionNotice): TranscriptionNotice[] {
  return [...linked(notices).filter((n) => n.recordingId !== notice.recordingId), notice]
}

export function linked(notices: TranscriptionNotice[]): TranscriptionNotice[] {
  return notices.filter((n) => n.recordingId !== null)
}
