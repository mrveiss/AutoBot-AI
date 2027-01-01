// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The conversation's own microphone, watched by an AudioWorklet: for a voice over the reply (#1031), which is sound
// and not words, and for the audio itself, sent to the server's live channel (#22986).

import { getEnvPositiveInt } from '@autobot/ui'
import { openMicStream } from '@/composables/micCapture'

// One frame of audio. The server takes no binary message over one second, and no more than 50 messages a second.
const FRAME_MS = Math.min(1000, Math.max(40, getEnvPositiveInt(import.meta.env, 'VITE_VOICE_PCM_FRAME_MS', 100)))
const PCM_FRAME_SAMPLES = (16000 * FRAME_MS) / 1000 // at the 16 kHz the worklet gives
// A microphone that is listened to gives frames all the time, silent ones too: none for this long means it is gone.
const MIC_SILENT_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_MIC_SILENT_MS', 5000)
// A timer this far past its time did not run while the computer slept.
const MIC_LATE_MS = 1000

let _context: AudioContext | null = null
let _node: AudioWorkletNode | null = null
let _stream: MediaStream | null = null
let _opening: Promise<void> | null = null
let _run = 0 // counts closes, so a microphone that opens after one is closed again
let _pcmSink: PcmSink | null = null // takes the audio while somebody listens to it
let _lost: (() => void) | null = null // told when the microphone stops giving audio
let _silence: (() => void) | undefined // calls off the wait for the next frame
let _muted: (() => void) | undefined // calls off the wait for the microphone to be unmuted

type OffsetFrames = (sampleRate: number) => number
type PcmSink = (frame: ArrayBuffer) => void

function _askForPcm(): void {
  _node?.port.postMessage({ type: 'pcm', on: _pcmSink !== null, frameSamples: PCM_FRAME_SAMPLES })
}

/** A dead microphone is closed, so that the next open makes a new one, and whoever listened is told. */
function _lose(): void {
  const lost = _lost
  closeBargeInMonitor()
  lost?.()
}

/**
 * Take the microphone for lost after MIC_SILENT_MS, unless called off. After a sleep the overdue timer runs before
 * what was queued meanwhile, so a late one waits once more.
 */
function _loseLater(): () => void {
  let timer: ReturnType<typeof setTimeout>
  const arm = (): void => {
    const due = Date.now() + MIC_SILENT_MS
    timer = setTimeout(() => (Date.now() - due > MIC_LATE_MS ? arm() : _lose()), MIC_SILENT_MS)
  }
  arm()
  return () => clearTimeout(timer)
}

function _expectAudio(): void {
  _silence?.()
  _silence = _pcmSink && _lost ? _loseLater() : undefined
}

/** A muted track still gives frames, of zeros: one that stays muted is as good as gone. */
function _watchMute(): void {
  if (_lost && _stream?.getTracks().some((track) => track.muted)) {
    _muted ??= _loseLater()
    return
  }
  _muted?.()
  _muted = undefined
}

function _watchTracks(stream: MediaStream, run: number): void {
  stream.getTracks().forEach((track) => {
    // Unplugged, or the permission withdrawn.
    track.onended = () => {
      if (run === _run) _lose()
    }
    // Muted by the system or a headset.
    track.onmute = track.onunmute = () => {
      if (run === _run) _watchMute()
    }
  })
  _watchMute()
}

/**
 * Hand each frame of the open microphone to *sink*, or stop doing so. Opening and closing stay the caller's, except
 * that a microphone which ends, stays muted or gives no more frames is closed here, and *lost* is called. With *lost*
 * and no *sink* it is only watched for ending and muting.
 */
export function listenPcm(sink: PcmSink | null, lost?: () => void): void {
  _pcmSink = sink
  _lost = lost ?? null
  _askForPcm()
  _expectAudio()
  _watchMute()
}

async function _open(offsetFrames: OffsetFrames, onVoice: (speaking: boolean) => void): Promise<void> {
  const run = _run
  try {
    const stream = await openMicStream()
    if (run !== _run) return stream.getTracks().forEach((t) => t.stop())
    _stream = stream
    _watchTracks(stream, run)
    const context = new AudioContext()
    _context = context
    await context.audioWorklet.addModule('/audio-vad-processor.js')
    if (run !== _run) return // the close closed both; a later open has its own

    const source = context.createMediaStreamSource(stream)
    // #12505: the worklet's silence window comes from the single tolerance knob
    _node = new AudioWorkletNode(context, 'vad-processor', {
      processorOptions: { offsetFrames: offsetFrames(context.sampleRate) },
    })
    _node.port.onmessage = (event) => {
      if (event.data.type !== 'pcm') return onVoice(Boolean(event.data.speaking))
      _expectAudio()
      _pcmSink?.(event.data.buffer)
    }
    source.connect(_node)
    if (_pcmSink) _askForPcm()
    void context.resume?.() // one made long after the tap that opened the conversation may start suspended
  } catch (error) {
    if (run !== _run) return
    closeBargeInMonitor() // half open is not open: the next call starts again
    throw error
  }
}

/** Open it, unless it is open or opening. A failure is thrown only while it is still wanted. */
export function openBargeInMonitor(offsetFrames: OffsetFrames, onVoice: (speaking: boolean) => void): Promise<void> {
  if (_node) return Promise.resolve()
  if (_opening) return _opening
  const opening = _open(offsetFrames, onVoice).finally(() => {
    if (_opening === opening) _opening = null
  })
  _opening = opening
  return opening
}

export function closeBargeInMonitor(): void {
  _run++
  _pcmSink = null
  _lost = null
  _silence?.()
  _muted?.()
  _silence = _muted = undefined
  _opening = null
  _node?.disconnect()
  _node = null
  _context?.close().catch(() => undefined) // already closed
  _context = null
  _stream?.getTracks().forEach((t) => t.stop())
  _stream = null
}
