// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The silence tolerance, the one setting of end-of-turn endpointing (#12505), and what each endpointer makes of it.
// It is the "silence" slider (500-3000ms) of the voice panel and overlay. It drives the Silero VAD `redemptionMs`
// and the AudioWorklet silence window; 800ms lets a conversational half-second pause through.

export const DEFAULT_SILENCE_THRESHOLD_MS = 800
/** How long after a reply its echo may still be heard (#1371). */
export const ECHO_TAIL_MS = 350
const MIN_SILENCE_THRESHOLD_MS = 500
const MAX_SILENCE_THRESHOLD_MS = 3000

// AudioWorklet render quantum is fixed at 128 samples (#1031); one VAD
// silence "frame" therefore lasts 128/sampleRate seconds.
const _WORKLET_FRAME_SAMPLES = 128

/**
 * Map the silence-tolerance knob (ms) to the Silero VAD `redemptionMs`
 * (frames-of-silence-before-end), clamped to the supported slider range.
 */
export function _silenceMsToRedemptionMs(ms: number): number {
  return Math.min(
    MAX_SILENCE_THRESHOLD_MS,
    Math.max(MIN_SILENCE_THRESHOLD_MS, Math.round(ms)),
  )
}

/**
 * Map the silence-tolerance knob (ms) to the number of consecutive
 * sub-threshold AudioWorklet frames that confirm end-of-speech (#12505).
 */
export function _silenceMsToOffsetFrames(ms: number, sampleRate: number): number {
  const frameMs = (_WORKLET_FRAME_SAMPLES / sampleRate) * 1000
  return Math.max(1, Math.round(_silenceMsToRedemptionMs(ms) / frameMs))
}
