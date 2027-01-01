// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The voice conversation's own recognition, as opposed to the browser's (#1030). Hands-free and full-duplex send the
// microphone to the server's live channel, which finds each utterance (#22986). Where that cannot be used, Silero VAD
// finds them in the page and each is uploaded. Walkie-talkie hands its recording in here too.

import { watch, type Ref } from 'vue'
import { openMicStream } from '@/composables/micCapture'
import { watchMicStream } from '@/composables/micWatch'
import { _silenceMsToRedemptionMs } from '@/composables/voiceEndpointing'
import { isMicRefusal, transcribeSpeech } from '@/composables/localSpeech'
import { type TranscriptionNotice, linked, withNotice } from '@/composables/transcriber/queuedTranscription'
import { heardTurn, previousLanguage, shortLanguage, spokenIn } from '@/composables/voiceTurnLanguage'
import { speechEnded } from '@/composables/voiceTiming'
import type { createTurnHold } from '@/composables/turnHold'
import type { createReplySlot } from '@/composables/voiceReply'
import type { ConversationMode, ConversationState } from '@/composables/useVoiceConversation'
import type { createSpokenMemory } from '@/utils/echoText'
import { createStreamRecognition } from '@/composables/voiceStreamRecognition'
import type { WakeGate } from '@/composables/voiceWakeGate'
import type { TurnLanguage } from '@/utils/turnLanguage'
import { hasEndWords } from '@/utils/turnEnd'
import { createLogger } from '@/utils/debugUtils'
import { float32ToWav } from '@/utils/float32ToWav'

const logger = createLogger('voiceOwnRecognition')

export type MicMode = 'fullDuplex' | 'walkieTalkie' | 'handsFree'

/** What of the conversation the recognition reads and changes. */
export interface OwnRecognitionHooks {
  state: Ref<ConversationState>
  mode: Ref<ConversationMode>
  isActive: Ref<boolean>
  errorMessage: Ref<string>
  audioLevel: Ref<number>
  silenceThreshold: Ref<number>
  /** What is shown of speech that is not sent yet. */
  currentTranscript: Ref<string>
  /** A voice over the reply began or ended, in full-duplex (#1031). */
  onVoice: (speaking: boolean) => void
  micAccessAvailable: Ref<boolean>
  transcriptionNotices: Ref<TranscriptionNotice[]>
  hold: ReturnType<typeof createTurnHold>
  replies: ReturnType<typeof createReplySlot>
  spoken: ReturnType<typeof createSpokenMemory>
  /** The preferred language, for the words a sentence does not end on. */
  preferred: () => string
  /** For a while after a reply, what is heard is taken to be its echo (#1371). */
  coolingDown: () => boolean
  startCooldown: () => void
  /** The browser's recogniser is listening. */
  recogniserOpen: () => boolean
  /** The words to send now; '' while they wait for the rest (#13105). */
  wordsToSend: (text: string) => string
  dispatch: (text: string) => void
  micContextError: (modeKey: MicMode) => string
  say: (key: string) => string
  /** The wake word of hands-free mode (#20976). */
  wake?: WakeGate
}

/** When speech began, and whether it needed no wake word then. */
interface Spoken {
  at: number
  open: boolean
}

export function createOwnRecognition(hooks: OwnRecognitionHooks) {
  const { state, isActive, errorMessage, hold, replies } = hooks
  const heardOverReply = new WeakSet<Blob>() // clips kept for later that were spoken over a reply
  const spokenWhen = new WeakMap<Blob, Spoken>() // when each clip's speech began (#20976)
  let spoken: Spoken = { at: 0, open: true } // of what the detector hears now
  let life = 0 // moved on when what is in hand is given up: a wake word check then changes nothing
  let unchecked: string[] = [] // rests of a held message that are being checked
  let inSpeech = false // the detector has heard speech begin and not yet end
  let transcribing = false // one utterance is in hand
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  let sileroVad: any = null
  let detectorRun = 0 // counts starts and stops of the detector, so a late load can tell it was stopped
  let loading = false // the detector is on its way
  let fallingBack = false // it is taking over from the live channel
  // Aborts an in-flight transcription when a new one starts.
  let controller: AbortController | null = null
  let turn = 0 // the utterance being transcribed; a teardown moves it on, so a late answer changes nothing
  let closeMicrophone: () => void = () => undefined // the detector's own, and the watch on it

  /** The words in *audio*; a turn without any leaves a notice saying why (#23731). */
  async function transcribe(
    audio: Blob, asked: number, said: Spoken,
  ): Promise<{ text: string; language?: TurnLanguage | null }> {
    controller?.abort()
    controller = new AbortController()
    // #20976: speech that still needs the wake word is not to be saved by the server.
    const unkept = !hold.holding && !!hooks.wake?.applies() && !hooks.wake.admitted(said.at)
    const turnOf = { previous: previousLanguage(), unkept: unkept || undefined }
    const answer = await transcribeSpeech(audio, shortLanguage(), controller.signal, turnOf)
    const { text, language } = answer
    // Of such speech only what went wrong is said, without a link.
    let notice = answer.notice
    if (unkept && notice) notice = notice.tone === 'error' ? { ...notice, recordingId: null } : null
    // A turn that was given up leaves only the link to a recording the server kept.
    if (asked !== turn && !notice?.recordingId) return { text: '' }
    // A transcript that came back clears an earlier refusal, not the link to a queued recording.
    const notices = hooks.transcriptionNotices
    notices.value = notice ? withNotice(notices.value, notice) : linked(notices.value)
    return { text, language }
  }

  /** Let a reply that was spoken over go on, unless the person is still talking or more of their speech waits. */
  function goOn(): void {
    const about = inSpeech || transcribing || stream.speaking || stream.awaiting || hold.waiting
    if (!about) replies.noise()
  }

  /** A turn that produced nothing to send: while something still listens, listening goes on. */
  function awaitNextSpeech(): void {
    const listening = sileroVad || loading || stream.active || hooks.recogniserOpen()
    state.value = isActive.value && listening ? 'listening' : 'idle'
  }

  /** No words: a reply that was spoken over goes on, else listening does. */
  function nothingHeard(): void {
    hold.nothing()
    if (replies.overheard) goOn()
    else if (!replies.following) awaitNextSpeech()
  }

  /** Send the words of an utterance, or hold them for the rest of the sentence. */
  function accept(text: string, language: TurnLanguage | null, heardAt: number, cut: boolean): void {
    // #20976: speech still being checked for the wake word is speech still expected, as while it is transcribed.
    if (hooks.wake?.applies()) hold.expecting(stream.awaiting || hooks.wake.pending())
    speechEnded(heardAt) // #21365: a cough over a reply must not replace the reply's record
    heardTurn(language)
    if (cut) hold.goesOn() // in every language: one long utterance is one message
    const whole = hooks.wordsToSend(text)
    if (whole) hooks.dispatch(whole)
    else awaitNextSpeech() // held: the rest of the sentence is listened for
  }

  /** What an utterance was heard to say: sent, held for the rest of it, or nothing. */
  function heard(
    text: string, language: TurnLanguage | null, overReply: boolean, heardAt: number, cut = false,
    startedAt = Date.now(),
  ): Promise<void> | void {
    if (!text || !isActive.value) nothingHeard()
    else if (overReply && hooks.spoken.isEcho(text)) {
      nothingHeard()
      if (state.value === 'listening') hooks.startCooldown() // the reply is over: its tail may follow
    } else if (!hooks.wake?.applies()) {
      accept(text, language, heardAt, cut)
    } else {
      // #20976: only what the wake word lets through goes on; what it does not is used nowhere.
      const asked = life
      const ofHeld = hold.holding
      if (ofHeld) {
        unchecked.push(text)
        hold.expecting(true) // held words wait while their rest is looked at
      }
      return hooks.wake.admit(text, startedAt).then((words) => {
        if (asked !== life) return
        if (ofHeld) unchecked.shift()
        hold.expecting(stream.awaiting || !!hooks.wake?.pending())
        if (words) accept(words, language, heardAt, cut)
        else nothingHeard()
        // A clip kept while this was checked is next, whichever way the checked words came in.
        if (!transcribing && !hooks.wake?.pending()) recogniseNext()
      })
    }
  }

  /** Speech that ended while the one before was being transcribed is next (#13105). */
  function recogniseNext(): void {
    const next = hold.next()
    if (next) recognise(next)
  }

  /** Transcribe one utterance and send it, unless the conversation was closed or changed mode meanwhile. */
  function recognise(audio: Blob): void {
    const heardAt = performance.now()
    const asked = ++turn
    const overReply = replies.overheard || heardOverReply.has(audio)
    const said = spokenWhen.get(audio) ?? { at: Date.now(), open: true }
    transcribing = true
    hold.transcribing()
    // Over a reply only words change the state, and so does speech that still needs the wake word (#20976).
    if (!replies.overheard && said.open) state.value = 'processing'
    transcribe(audio, asked, said)
      .then(({ text, language }) => {
        if (asked !== turn) return
        transcribing = false
        // A wake word check goes on to the next clip itself, when it settles.
        if (!heard(text, language ?? null, overReply, heardAt, false, said.at)) recogniseNext()
      })
      .catch((err) => {
        if (asked !== turn) return
        transcribing = false
        logger.error('Transcription error:', err)
        errorMessage.value = hooks.say('transcriptionFailed')
        nothingHeard()
        recogniseNext()
      })
  }

  /** Called by Silero VAD when speech ends: encode, transcribe, dispatch. */
  function onSpeechEnd(audio: Float32Array): void {
    inSpeech = false
    if (!isActive.value) return hold.quiet()
    if (transcribing || hooks.wake?.pending()) {
      // Kept for the rest of a sentence (#13105), because it may be the words that interrupt (#16805), or because
      // it may be the message that follows the wake word (#20976).
      const clip = markWake(float32ToWav(audio, 16000))
      if (replies.overheard) heardOverReply.add(clip)
      const keep = replies.overheard || !!hooks.wake?.applies() || hasEndWords(spokenIn(hooks.preferred()))
      return hold.defer(clip, keep)
    }
    // Speech over a reply is taken whatever the state: its words decide whether it interrupts (#16805).
    // Issue #1371: Ignore VAD events during TTS cooldown to prevent echo loop.
    // Silero VAD captures TTS speaker audio via mic; without this guard the
    // captured audio would be transcribed and sent back to the LLM.
    if (!replies.overheard && (state.value !== 'listening' || hooks.coolingDown())) return hold.quiet()
    recognise(markWake(float32ToWav(audio, 16000)))
  }

  function markWake(clip: Blob): Blob {
    spokenWhen.set(clip, spoken)
    return clip
  }

  /** The detector's microphone gives nothing any more: the detector is stopped, and that is said. */
  function micLost(): void {
    stop()
    inSpeech = false
    hold.quiet()
    errorMessage.value = hooks.say('micLost')
    if (!replies.following && state.value !== 'speaking') state.value = 'idle'
  }

  /** The stream of the detector of *run*, watched. Held here too: a detector that fails to load leaves it open. */
  async function openDetectorMicrophone(run: number): Promise<MediaStream> {
    const stream = await openMicStream()
    const release = (): void => stream.getTracks().forEach((track) => track.stop())
    if (run !== detectorRun) {
      release() // stopped while the browser was opening it
      return stream
    }
    closeMicrophone()
    const watched = watchMicStream(stream, micLost)
    closeMicrophone = () => {
      watched.stop()
      release()
    }
    return stream
  }

  function detectorOptions(run: number) {
    return {
      // Issue #1150: provide explicit asset paths so MicVAD can fetch its
      // ONNX model (silero_vad_legacy.onnx), worklet bundle, and WASM runtime
      // from the root of the frontend — these are copied to dist/ by the
      // vadAssetsPlugin in vite.config.ts.
      baseAssetPath: '/',
      onnxWASMBasePath: '/',
      getStream: () => openDetectorMicrophone(run), // with the processing the user chose (#23312)
      resumeStream: () => openDetectorMicrophone(run),
      positiveSpeechThreshold: 0.8,
      minSpeechMs: 150,
      // #12505: derive from the single silence-tolerance knob (was a
      // hardcoded 250ms that cut speech off on a natural pause).
      redemptionMs: _silenceMsToRedemptionMs(hooks.silenceThreshold.value),
      onSpeechStart: () => {
        inSpeech = true
        spoken = { at: Date.now(), open: hooks.wake?.isOpen() ?? true }
        hold.speaking()
      },
      onVADMisfire: () => {
        inSpeech = false
        hold.quiet()
        goOn()
      },
      onSpeechEnd,
      onFrameProcessed: (probs: { isSpeech: number }) => {
        hooks.audioLevel.value = probs.isSpeech
      },
    }
  }

  function detectorFailed(error: Error, modeKey: MicMode): void {
    // #1311: distinguish mic-denied from ONNX/WASM init failures
    if (isMicRefusal(error)) {
      errorMessage.value = hooks.micContextError(modeKey)
    } else if (modeKey === 'fullDuplex') {
      errorMessage.value = hooks.say('fullDuplexInitFailed')
    } else if (typeof SharedArrayBuffer === 'undefined' || error.message?.includes('SharedArrayBuffer')) {
      errorMessage.value = hooks.say('isolationRequired')
    } else {
      errorMessage.value = hooks.say('handsFreeInitFailed')
    }
    state.value = 'idle'
  }

  const micMode = (): MicMode => (hooks.mode.value === 'full-duplex' ? 'fullDuplex' : 'handsFree')

  /** Listen for each utterance of hands-free and full-duplex: on the server, else with the page's detector. */
  async function start(): Promise<void> {
    if (sileroVad || loading || stream.active) {
      state.value = 'listening'
      return
    }
    if (!hooks.micAccessAvailable.value) {
      errorMessage.value = hooks.micContextError(micMode())
      state.value = 'idle'
      return
    }
    return stream.available ? stream.start() : startDetector()
  }

  /** Start Silero VAD, which finds each utterance in the page (#1030). */
  async function startDetector(): Promise<void> {
    const modeKey = micMode()
    const run = ++detectorRun
    loading = true
    state.value = 'listening'
    try {
      const { MicVAD } = await import('@ricky0123/vad-web')
      const detector = await MicVAD.new(detectorOptions(run))
      if (run !== detectorRun) {
        detector.destroy() // stopped while it loaded: it must not keep the microphone open
        return
      }
      sileroVad = detector
      sileroVad.start()
      loading = fallingBack = false
      settle()
      logger.debug('Silero VAD started:', modeKey)
    } catch (e) {
      if (run !== detectorRun) return
      loading = fallingBack = false
      closeMicrophone()
      logger.error('Silero VAD init failed:', e)
      detectorFailed(e instanceof Error ? e : new Error(String(e)), modeKey)
    }
  }

  /** The live channel cannot be used: the detector takes over, and a reply being spoken goes on. */
  function fallBack(): void {
    const spoken = state.value === 'speaking' || replies.following ? state.value : null
    fallingBack = true
    void startDetector()
    if (spoken) state.value = spoken
  }

  /** "Listening" is shown only while audio is really taken; until then "connecting" (#22986). */
  function settle(): void {
    const deaf = (stream.active && !stream.hearing) || (fallingBack && loading)
    if (deaf && state.value === 'listening') state.value = 'connecting'
    else if (!deaf && state.value === 'connecting') awaitNextSpeech()
  }

  const stream = createStreamRecognition({
    ...hooks, heard, nothingHeard, goOn, awaitNextSpeech, fallBack, changed: settle,
  })
  watch(state, settle, { flush: 'sync' }) // whoever says "listening" while nothing is heard is corrected at once

  function stop(): void {
    detectorRun++
    loading = fallingBack = false
    stream.stop()
    closeMicrophone()
    if (sileroVad) {
      try { sileroVad.destroy() } catch { /* ignore */ }
      sileroVad = null
    }
    hooks.audioLevel.value = 0
  }

  return {
    start,
    stop,
    recognise,
    awaitNextSpeech,
    /** Give up the utterance in hand: its answer changes nothing. */
    giveUp(): void {
      turn++
      life++
      transcribing = false
      unchecked.forEach(hold.append) // a turn ended by hand sends them, unchecked, with what is held
      unchecked = []
      stream.forget()
      hooks.wake?.reset()
    },
    /** The chat's language or the silence tolerance may have changed. */
    remembered: stream.sync,
    /** A new conversation, or another mode, tries the live channel again. */
    retryChannel: stream.retryChannel,
    /** Test-only: forget everything without touching the detector. */
    reset(): void {
      stream.stop()
      stream.retryChannel()
      closeMicrophone()
      inSpeech = false
      transcribing = false
      spoken = { at: 0, open: true }
      unchecked = []
      life++
      sileroVad = null
      loading = fallingBack = false
      detectorRun++
      controller = null
    },
    get inSpeech(): boolean {
      return inSpeech || stream.speaking
    },
    get transcribing(): boolean {
      return transcribing || stream.awaiting
    },
    get detecting(): boolean {
      return sileroVad !== null || loading || stream.active
    },
  }
}
