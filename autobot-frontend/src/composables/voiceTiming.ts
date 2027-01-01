// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #21365: how long one spoken reply took to be heard, one log line per reply. A record holds times only, never
// what was said or written. Every mark is taken on the page's clock (`performance.now`), so no two clocks are
// subtracted: nothing here says what the server and the speech worker spent between `requestSent` and `firstChunk`.

import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('voiceTiming')

/**
 * In the order they happen: end of speech as detected (after the silence setting), transcript ready, first reply
 * text on the page, first text handed to speech, first request sent, first audio received, first audio due to play.
 */
export type ReplyMark =
  | 'speechEnd'
  | 'transcript'
  | 'firstToken'
  | 'boundary'
  | 'requestSent'
  | 'firstChunk'
  | 'firstSample'

let _marks: Partial<Record<ReplyMark, number>> | null = null
let _sent = false // the turn of this record has gone to the chat

function _mark(mark: ReplyMark, at = performance.now()): void {
  if (_marks && _marks[mark] === undefined) _marks[mark] = at
}

/** A voice turn begins: its record replaces one that was never heard. */
export function speechEnded(at = performance.now()): void {
  _marks = {}
  _sent = false
  _mark('speechEnd', at)
}

/** Without an end of speech (the browser's recogniser) the record of the turn begins here. */
export function transcriptReady(): void {
  if (!_marks || _marks.transcript !== undefined || _marks.firstToken !== undefined) {
    _marks = {}
    _sent = false
  }
  _mark('transcript')
}

/** A turn goes to the chat: a transcribed one keeps its record, a typed one begins its own. */
export function turnSent(): void {
  if (!_marks || _sent || _marks.transcript === undefined) _marks = {}
  _sent = true
}

/** Reply text reached the page. The turn's first is kept; further messages of its reply change nothing. */
export function replyText(): void {
  _mark('firstToken')
}

export function textBoundary(): void {
  _mark('boundary')
}

export function requestSent(): void {
  if (_marks?.boundary !== undefined) _mark('requestSent')
}

export function firstChunk(): void {
  if (_marks?.requestSent !== undefined) _mark('firstChunk')
}

/** The first audio is on the timeline, to be heard in *inMs*: the record is complete and written. */
export function firstSample(inMs: number): void {
  if (_marks?.firstChunk === undefined) return
  _mark('firstSample', performance.now() + inMs)
  const entries = Object.entries(_marks) as [ReplyMark, number][]
  const start = entries[0][1]
  const record = Object.fromEntries(entries.map(([mark, at]) => [mark, Math.round(at - start)]))
  logger.info(`reply timing in ms ${JSON.stringify(record)}`)
  _marks = null
}

/** A reply stopped before it was heard has no record. */
export function replyStopped(): void {
  if (_marks?.boundary !== undefined) _marks = null
}
