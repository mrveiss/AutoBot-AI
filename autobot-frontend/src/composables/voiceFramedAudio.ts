// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The framed audio of `/voice/synthesize` with `stream=true` (#13215), read frame by frame.

import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('voiceFramedAudio')

// #13215: chunked TTS wire format. The backend answers /voice/synthesize with
// `[4-byte big-endian length][WAV]` frames when `stream=true` is sent, marked
// by this header, so the first ~250ms can play while the rest is still being
// synthesized. Must stay in step with api/voice_synthesis.py's AUDIO_STREAM_FRAMING*.
export const FRAMING_HEADER = 'X-Audio-Framing'
export const FRAMING_VALUE = 'length-prefixed-wav'
const FRAME_HEADER_BYTES = 4

/**
 * Read the backend's `[4-byte big-endian length][WAV]` framing, scheduling each
 * mini-WAV the instant it arrives (#13215).
 *
 * The chunks are separate, independently-decodable WAV files — concatenating
 * them and handing the result to decodeAudioData would only ever decode the
 * first one, so they must be split here and handed to `schedule` one by one, which puts
 * them on the gapless timeline the WebSocket path uses. Returns true when some or all of the audio was lost.
 */
export async function playFramedAudio(
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
  schedule: (wav: ArrayBuffer) => Promise<void>,
): Promise<boolean> {
  const reader = body.getReader()
  let buffer = new Uint8Array(0)
  let played = 0
  let lost = false
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (value?.length) {
        const merged = new Uint8Array(buffer.length + value.length)
        merged.set(buffer)
        merged.set(value, buffer.length)
        buffer = merged
      }
      // Drain every complete frame currently buffered before reading again.
      for (;;) {
        if (buffer.length < FRAME_HEADER_BYTES) break
        const view = new DataView(buffer.buffer, buffer.byteOffset, buffer.byteLength)
        const size = view.getUint32(0, false)
        if (buffer.length < FRAME_HEADER_BYTES + size) break
        // A zero-length frame is reachable: readexactly(0) returns b'' without
        // raising, so a 0 header from the worker propagates an empty chunk.
        // decodeAudioData rejects on it, which would abandon every remaining
        // frame of the utterance — skip it instead.
        if (size === 0) {
          buffer = buffer.slice(FRAME_HEADER_BYTES)
          continue
        }
        const wav = buffer.slice(FRAME_HEADER_BYTES, FRAME_HEADER_BYTES + size)
        buffer = buffer.slice(FRAME_HEADER_BYTES + size)
        // One undecodable frame must not silence the rest of the reply — the
        // WebSocket path already guards per-chunk this way.
        if (signal.aborted) return false // frames already buffered belong to a stopped reply
        try {
          await schedule(wav.buffer as ArrayBuffer)
          played++
        } catch (error) {
          lost = true
          logger.warn('TTS frame decode failed; skipping frame', error)
        }
      }
      if (done) break
    }
  } finally {
    // Releases the response body on an abort or a throw; without this the
    // stream stays locked and the connection is never cancelled.
    reader.cancel().catch(() => {})
  }
  if (buffer.length > 0) {
    logger.warn('TTS stream ended mid-frame; dropped', buffer.length, 'trailing bytes')
  }
  return lost || buffer.length > 0 || played === 0
}
