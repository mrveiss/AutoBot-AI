// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Full-duplex's own microphone, watched by an AudioWorklet for a voice over the reply (#1031). It reports sound,
// not words: what a sound was is for the caller to find out.

import { openMicStream } from '@/composables/micCapture'

let _context: AudioContext | null = null
let _node: AudioWorkletNode | null = null
let _stream: MediaStream | null = null
let _run = 0 // counts closes, so a microphone that opens after one is closed again

/** Open it, unless it is open. A failure is thrown only while it is still wanted. */
export async function openBargeInMonitor(
  offsetFrames: (sampleRate: number) => number,
  onVoice: (speaking: boolean) => void,
): Promise<void> {
  if (_context) return
  const run = _run
  try {
    const stream = await openMicStream()
    if (run !== _run) return stream.getTracks().forEach((t) => t.stop())
    _stream = stream
    const context = new AudioContext()
    _context = context
    await context.audioWorklet.addModule('/audio-vad-processor.js')
    if (run !== _run) return // the close closed both; a later open has its own

    const source = context.createMediaStreamSource(stream)
    // #12505: the worklet's silence window comes from the single tolerance knob
    _node = new AudioWorkletNode(context, 'vad-processor', {
      processorOptions: { offsetFrames: offsetFrames(context.sampleRate) },
    })
    _node.port.onmessage = (event) => onVoice(Boolean(event.data.speaking))
    source.connect(_node)
  } catch (error) {
    if (run === _run) throw error
  }
}

export function closeBargeInMonitor(): void {
  _run++
  _node?.disconnect()
  _node = null
  _context?.close().catch(() => undefined) // already closed
  _context = null
  _stream?.getTracks().forEach((t) => t.stop())
  _stream = null
}
