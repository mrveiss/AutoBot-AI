// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The one microphone capture (#23312).
 *
 * Every audio `getUserMedia` call goes through {@link openMicStream}. It asks the browser for echo
 * cancellation, noise suppression and automatic gain control, so AutoBot's own voice from the speakers does
 * not reach the microphone, get transcribed, or trigger barge-in. The voice settings switch
 * ({@link setMicAudioProcessing}) turns all three off for headsets and studio microphones, which do their own.
 * What the browser actually applied is read back from the track and logged once per page session.
 *
 * The preference lives here, with its own storage key, so the light voice composables that capture audio do
 * not import the whole preferences module and its account-sync chain.
 */
import { ref } from 'vue'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('micCapture')

const STORAGE_KEY = 'autobot-mic-audio-processing'

/** Whether the browser's echo cancellation, noise suppression and gain control are requested (default on). */
export const micAudioProcessing = ref<boolean>(readStored())

let appliedLogged = false

function readStored(): boolean {
  try {
    return localStorage.getItem(STORAGE_KEY) !== 'off'
  } catch {
    return true // storage unavailable: the safe default for loudspeaker playback
  }
}

// Another tab flipping the switch applies here too, from the next capture on. A null key is that
// tab's localStorage.clear(), which resets the switch to its default.
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('storage', (event) => {
    if (event.key === STORAGE_KEY || event.key === null) micAudioProcessing.value = readStored()
  })
}

/** Persist the switch; it applies to the next capture. */
export function setMicAudioProcessing(on: boolean): void {
  micAudioProcessing.value = on
  try {
    localStorage.setItem(STORAGE_KEY, on ? 'on' : 'off')
  } catch (error) {
    logger.warn('Could not store the microphone processing preference', error)
  }
}

/** The audio constraints every capture requests: all three processing stages on or off together. */
export function micConstraints(processing: boolean): MediaTrackConstraints {
  return { echoCancellation: processing, noiseSuppression: processing, autoGainControl: processing }
}

/** Whether this page can open the microphone: `getUserMedia` exists only in a secure, trusted-HTTPS context (#1059). */
export function canOpenMic(): boolean {
  return (
    typeof window !== 'undefined' &&
    !!window.isSecureContext &&
    !!navigator.mediaDevices?.getUserMedia
  )
}

/** Open the microphone with the processing the user chose; the one place audio `getUserMedia` is called. */
export async function openMicStream(): Promise<MediaStream> {
  const requested = micAudioProcessing.value
  const stream = await navigator.mediaDevices.getUserMedia({ audio: micConstraints(requested) })
  logAppliedOnce(stream, requested)
  return stream
}

function logAppliedOnce(stream: MediaStream, requested: boolean): void {
  if (appliedLogged || typeof stream.getAudioTracks !== 'function') return
  const track = stream.getAudioTracks()[0]
  if (!track || typeof track.getSettings !== 'function') return
  appliedLogged = true
  const applied = track.getSettings()
  // A browser may ignore a constraint it does not support: this is what was actually applied.
  logger.info('Microphone audio processing', {
    requested,
    echoCancellation: applied.echoCancellation,
    noiseSuppression: applied.noiseSuppression,
    autoGainControl: applied.autoGainControl,
  })
}
