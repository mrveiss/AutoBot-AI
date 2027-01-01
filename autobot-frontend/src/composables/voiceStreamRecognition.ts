// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Hands-free and full-duplex over the server's live audio channel (#22986): the microphone, the connection, and what
// happens when either fails. Where the channel cannot be used, the page's own detector records and uploads each
// utterance to the same configured recogniser. Nothing here picks another recogniser.

import { watch, type Ref } from 'vue'
import { getEnvPositiveInt } from '@autobot/ui'
import { closeBargeInMonitor, listenPcm, openBargeInMonitor } from '@/composables/bargeInMonitor'
import { openVoiceAudioSocket, type ChannelMessage, type VoiceAudioSocket } from '@/composables/voiceAudioSocket'
import { createStreamUtterances, type UtteranceHooks } from '@/composables/voiceStreamUtterances'
import { _silenceMsToOffsetFrames, _silenceMsToRedemptionMs } from '@/composables/voiceEndpointing'
import { isMicRefusal } from '@/composables/localSpeech'
import { notifyLiveAudioUnavailable } from '@/composables/voiceOutputNotices'
import { previousLanguage, shortLanguage } from '@/composables/voiceTurnLanguage'
import type { ConversationMode } from '@/composables/useVoiceConversation'
import type { MicMode } from '@/composables/voiceOwnRecognition'
import { buildAuthenticatedWsSubprotocols } from '@/utils/buildAuthenticatedWsUrl'
import { createLogger } from '@/utils/debugUtils'
import i18n from '@/i18n'

const logger = createLogger('voiceStreamRecognition')

const RETRIES = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_AUDIO_RETRIES', 3)
const RETRY_MS = getEnvPositiveInt(import.meta.env, 'VITE_VOICE_AUDIO_RETRY_MS', 500)
const STABLE_MS = 60000 // a connection that lasted this long starts the count of failures again
const NOT_CONFIGURED = 'speech.not_configured'
const NOT_ADMITTED = [4001, 4003]
// Said before the close when sign-in or the right is lost while connected.
const ACCESS_LOST = ['voice.authentication_required', 'voice.permission_required']
const UNUSABLE = [1008, 4009, 4029] // asking again would be answered the same

export interface StreamHooks extends UtteranceHooks {
  mode: Ref<ConversationMode>
  audioLevel: Ref<number>
  silenceThreshold: Ref<number>
  /** A voice over the reply began or ended, in full-duplex (#1031). */
  onVoice: (speaking: boolean) => void
  micContextError: (modeKey: MicMode) => string
  /** Go on without the channel: record and upload each utterance. */
  fallBack: () => void
}

const level = (frame: ArrayBuffer): number => {
  const samples = new Int16Array(frame)
  const sum = samples.reduce((total, sample) => total + sample * sample, 0)
  return Math.min(1, (Math.sqrt(sum / (samples.length || 1)) / 32768) * 10)
}

export function createStreamRecognition(hooks: StreamHooks) {
  const { state, mode, replies, errorMessage } = hooks
  const utterances = createStreamUtterances(hooks)
  let wanted = false // listening through the channel, connected or not yet
  let unusable = false // it could not be used in this conversation
  let run = 0 // counts starts and stops, so a microphone that opens late is told
  let socket: VoiceAudioSocket | null = null
  let readyAt: number | null = null
  let failures = 0
  let retry: ReturnType<typeof setTimeout> | undefined
  let code = '' // the last error that named no utterance
  let told = '' // the settings the server has
  let pausing = false
  let unwatch: (() => void) | null = null

  const settings = () => ({
    language_hint: shortLanguage(),
    previous_language: previousLanguage(),
    silence_ms: _silenceMsToRedemptionMs(hooks.silenceThreshold.value),
  })

  /** Tell the server what has changed since it was last told. */
  function sync(): void {
    if (!socket || readyAt === null) return
    const now = settings()
    if (JSON.stringify(now) === told) return
    told = JSON.stringify(now)
    socket.control({ type: 'config', ...now })
  }

  /** Hands-free has no barge-in: a reply and its echo are not sent to be recognised. */
  const paused = (): boolean =>
    mode.value === 'hands-free' && (replies.following || state.value === 'speaking' || hooks.coolingDown())

  function onFrame(frame: ArrayBuffer): void {
    hooks.audioLevel.value = level(frame)
    const pause = paused()
    if (pause && !pausing) socket?.control({ type: 'reset' })
    pausing = pause
    if (!pause) socket?.audio(frame)
  }

  function onMessage(message: ChannelMessage): void {
    if (message.type === 'error' && message.utterance === undefined) {
      code = message.code ?? '' // the close follows
      return
    }
    if (message.type === 'speech_start') sync()
    if (message.type === 'final') failures = 0
    utterances.take(message)
  }

  function connect(): void {
    const now = settings()
    told = JSON.stringify(now)
    code = ''
    readyAt = null
    socket = openVoiceAudioSocket(
      { language: '', ...now },
      {
        ready: () => {
          readyAt = performance.now()
          sync()
        },
        message: onMessage,
        stalled: () => {
          errorMessage.value = hooks.say('connectionSlow')
        },
        closed: onClosed,
      },
    )
  }

  function onClosed(closeCode: number, reason: string): void {
    const lasted = readyAt === null ? null : performance.now() - readyAt
    const why = reason || code
    socket = null
    readyAt = null
    logger.warn('The live audio channel closed:', closeCode, why)
    utterances.lost()
    if (why === NOT_CONFIGURED) return halt(i18n.global.t('speechRecognition.notConfigured'))
    if (NOT_ADMITTED.includes(closeCode) || ACCESS_LOST.includes(why)) return halt(hooks.say('accessRefused'))
    if (UNUSABLE.includes(closeCode)) return giveUpChannel()
    if (closeCode === 1000 && lasted !== null) return connect() // the longest session, or an idle one
    if (lasted !== null && lasted >= STABLE_MS) failures = 0
    if (++failures > RETRIES) return giveUpChannel()
    retry = setTimeout(connect, RETRY_MS * 2 ** (failures - 1))
  }

  function stop(): void {
    run++
    clearTimeout(retry)
    unwatch?.()
    unwatch = null
    socket?.close()
    socket = null
    readyAt = null
    utterances.forget()
    if (!wanted) return
    wanted = false
    listenPcm(null)
    closeBargeInMonitor()
  }

  /** Stop listening and say why; nothing is tried in its place. */
  function halt(message: string): void {
    stop()
    errorMessage.value = message
    if (!replies.following && state.value !== 'speaking') state.value = 'idle'
  }

  function giveUpChannel(): void {
    unusable = true
    wanted = false // so that stop() leaves the microphone to the lines below
    stop()
    listenPcm(null)
    // Full-duplex keeps its microphone: it still ducks a reply that is spoken over.
    if (mode.value !== 'full-duplex') closeBargeInMonitor()
    notifyLiveAudioUnavailable()
    hooks.fallBack()
  }

  /** Signing out stops the capture and closes the connection at once. */
  function watchSignIn(): void {
    unwatch = watch(
      () => buildAuthenticatedWsSubprotocols() === null,
      (signedOut) => { if (signedOut) halt('') },
      { flush: 'sync' },
    )
  }

  async function start(): Promise<void> {
    wanted = true
    failures = 0
    const mine = ++run
    state.value = 'listening'
    const duplex = mode.value === 'full-duplex'
    watchSignIn()
    try {
      await openBargeInMonitor(
        (rate) => _silenceMsToOffsetFrames(hooks.silenceThreshold.value, rate),
        duplex ? hooks.onVoice : () => undefined,
      )
    } catch (e) {
      if (mine !== run) return
      logger.error('The microphone could not be opened for the live channel:', e)
      const error = e instanceof Error ? e : new Error(String(e))
      if (isMicRefusal(error)) return halt(hooks.micContextError(duplex ? 'fullDuplex' : 'handsFree'))
      return giveUpChannel()
    }
    if (mine !== run) return
    listenPcm(onFrame)
    connect()
  }

  return {
    start,
    stop,
    sync,
    /** The utterance in hand is given up: its words change nothing. */
    forget: utterances.forget,
    /** A new conversation, or another mode, tries the channel again. */
    retryChannel(): void {
      unusable = false
    },
    get available(): boolean {
      return !unusable && typeof AudioWorkletNode !== 'undefined' && typeof WebSocket !== 'undefined'
    },
    get active(): boolean {
      return wanted
    },
    get speaking(): boolean {
      return utterances.speaking
    },
    get awaiting(): boolean {
      return utterances.awaiting
    },
  }
}
