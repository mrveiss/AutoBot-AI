// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * realtimeRemoteAudio.ts - plays the assistant's WebRTC audio stream (#23697).
 * An audio element, not the AudioContext TTS uses, so the browser's echo
 * canceller has the played signal as its reference. A blocked play() is told
 * with the same hint TTS playback shows, and retried on the next gesture.
 */

import { useToast } from '@autobot/ui'
import i18n from '@/i18n'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('realtimeRemoteAudio')
const GESTURE_EVENTS = ['pointerdown', 'keydown', 'touchstart'] as const

let _audio: HTMLAudioElement | null = null
let _retry: (() => void) | null = null

function _disarmRetry(): void {
  if (!_retry) return
  for (const evt of GESTURE_EVENTS) document.removeEventListener(evt, _retry)
  _retry = null
}

async function _start(audio: HTMLAudioElement): Promise<void> {
  try {
    await audio.play()
  } catch (e) {
    if (audio !== _audio) return // released while starting
    logger.warn('Remote audio playback failed:', e)
    if (!(e instanceof DOMException) || e.name !== 'NotAllowedError') return
    _disarmRetry()
    _retry = () => {
      _disarmRetry()
      void _start(audio)
    }
    for (const evt of GESTURE_EVENTS) document.addEventListener(evt, _retry)
    useToast().showToast(i18n.global.t('voice.tapToEnableAudio'), 'info')
  }
}

/** Play *stream*, replacing whatever was playing. */
export function playRemoteStream(stream: MediaStream): void {
  releaseRemoteAudio()
  _audio = new Audio()
  _audio.autoplay = true
  _audio.srcObject = stream
  void _start(_audio)
}

/** Stop playback and let go of the element and its stream. */
export function releaseRemoteAudio(): void {
  _disarmRetry()
  if (!_audio) return
  _audio.pause()
  _audio.srcObject = null
  _audio = null
}
