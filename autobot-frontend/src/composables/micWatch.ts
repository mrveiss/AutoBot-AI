// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Whether a microphone that is listened to still gives sound (#22986): one watch for each stream that is captured.

import { getEnvPositiveInt } from '@autobot/ui'

// A microphone gives frames all the time, silent ones too: none for this long, or muted as long, means it is gone.
const MIC_SILENT_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_MIC_SILENT_MS', 5000)
// A timer this far past its time did not run while the computer slept.
const MIC_LATE_MS = 1000

/**
 * Call *lost* after MIC_SILENT_MS, unless called off. After a sleep the overdue timer runs before what was queued
 * meanwhile, so a late one waits once more.
 */
export function afterSilence(lost: () => void): () => void {
  let timer: ReturnType<typeof setTimeout>
  const arm = (): void => {
    const due = Date.now() + MIC_SILENT_MS
    timer = setTimeout(() => (Date.now() - due > MIC_LATE_MS ? arm() : lost()), MIC_SILENT_MS)
  }
  arm()
  return () => clearTimeout(timer)
}

export interface MicWatch {
  /** Whether muting counts has changed. */
  recheckMute: () => void
  /** Nothing is reported after this. */
  stop: () => void
}

/**
 * Call *lost* when a track of *stream* ends (unplugged, or the permission withdrawn), or stays muted (by the system or
 * a headset: it then gives zeros) while *muteCounts*.
 */
export function watchMicStream(stream: MediaStream, lost: () => void, muteCounts = (): boolean => true): MicWatch {
  let unmuted: (() => void) | undefined // calls off the wait for the microphone to be unmuted
  const callOff = (): void => {
    unmuted?.()
    unmuted = undefined
  }
  const recheckMute = (): void => {
    if (muteCounts() && stream.getTracks().some((track) => track.muted)) unmuted ??= afterSilence(lost)
    else callOff()
  }
  stream.getTracks().forEach((track) => {
    track.onended = () => lost()
    track.onmute = track.onunmute = recheckMute
  })
  recheckMute()
  return {
    recheckMute,
    stop() {
      callOff()
      stream.getTracks().forEach((track) => {
        track.onended = track.onmute = track.onunmute = null
      })
    },
  }
}
