// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * useVoiceConversation.ts - Voice conversation state machine (#1029, #1030, #1031)
 * Manages walkie-talkie, hands-free, and full-duplex voice conversation modes.
 * Every mode but realtime recognises speech with AutoBot's own model; walkie-talkie and full-duplex use the
 * browser's recogniser instead only when the user has chosen it (#20094).
 * Hands-free and full-duplex find each utterance with Silero VAD (#1030).
 * Full-duplex adds WebSocket signaling + AudioWorklet VAD for barge-in (#1031).
 */

import { ref, computed, watch } from 'vue'
import { useVoiceOutput } from '@/composables/useVoiceOutput'
import { ReplyFollower, createReplySlot } from '@/composables/voiceReply'
import { createTurnHold } from '@/composables/turnHold'
import { notifyHeldWordsDropped } from '@/composables/voiceOutputNotices'
import { useRealtimeVoice } from '@/composables/useRealtimeVoice'
import { useChatController } from '@/models/controllers'
import { useChatStore } from '@/stores/useChatStore'
import { currentLanguage, heardTurn, listenIn, preferredLanguageChanged, previousLanguage, rememberTurn, resetTurnLanguage, shortLanguage, spokenIn, turnCode, turnOptions } from '@/composables/voiceTurnLanguage'
import { languageNotice, type TurnLanguage } from '@/utils/turnLanguage'
import { usePreferences } from '@/composables/usePreferences'
import { createLogger } from '@/utils/debugUtils'
import { canOpenMic, openMicStream } from '@/composables/micCapture'
import { closeBargeInMonitor, openBargeInMonitor } from '@/composables/bargeInMonitor'
import { DEFAULT_SILENCE_THRESHOLD_MS, _silenceMsToOffsetFrames, _silenceMsToRedemptionMs } from '@/composables/voiceEndpointing'
import { createSpokenMemory } from '@/utils/echoText'
import { hasEndWords } from '@/utils/turnEnd'
import { browserLanguageTag, browserRecogniser, browserSpeechChosen, browserSpeechOffline, conversationMode, type Recognition } from '@/composables/browserSpeech'
import { canRecord, isMicRefusal, maxUtteranceMinutes, recordUtterance, transcribeSpeech, type UtteranceRecording } from '@/composables/localSpeech'
import { type TranscriptionNotice, linked, withNotice } from '@/composables/transcriber/queuedTranscription'
import { speechEnded, transcriptReady } from '@/composables/voiceTiming'
import i18n from '@/i18n'
import { float32ToWav } from '@/utils/float32ToWav'

const logger = createLogger('useVoiceConversation')

export { _sanitizeForSpeech } from '@/composables/voiceReplyText'
export { DEFAULT_SILENCE_THRESHOLD_MS, _silenceMsToOffsetFrames, _silenceMsToRedemptionMs }

export type ConversationMode = 'walkie-talkie' | 'hands-free' | 'full-duplex' | 'realtime-webrtc'
export type ConversationState =
  | 'idle'
  | 'listening'
  | 'processing'
  | 'speaking'

export interface VoiceBubble {
  id: string
  sender: 'user' | 'assistant'
  content: string
  timestamp: number
}

// Module-level singletons — shared across all component instances (#1037)
const state = ref<ConversationState>('idle')
const mode = conversationMode
const _realtimeVoice = useRealtimeVoice()
const currentTranscript = ref('')
const bubbles = ref<VoiceBubble[]>([])
const isActive = ref(false)
const errorMessage = ref('')
// #23731: a recording that has no transcript yet, or was refused. A queued one stays until dismissed.
const transcriptionNotices = ref<TranscriptionNotice[]>([])

// Secure context check — getUserMedia requires HTTPS with a trusted cert (#1059)
const micAccessAvailable = ref(canOpenMic())

// Hands-free mode state (#1030)
const silenceThreshold = ref(DEFAULT_SILENCE_THRESHOLD_MS)
const audioLevel = ref(0)

let _recognition: Recognition | null = null // from start() to its end, so there is never a second one
let _stopAsked = false // the user ended the turn; the recogniser has not reported its end yet
let _voiceUnsubscribe: (() => void) | null = null
let _stoppedByHand = false // the person stopped listening: nothing opens the microphone until they ask again
let _inSpeech = false // the detector has heard speech begin and not yet end
let _transcribing = false // one utterance is in hand
// eslint-disable-next-line @typescript-eslint/no-explicit-any
let _sileroVad: any = null
let _detectorRun = 0 // counts starts and stops of the detector, so a late load can tell it was stopped
let _recording: UtteranceRecording | null = null // walkie-talkie: from opening the microphone to its end
// AbortController for transcription requests — aborts in-flight call when new recording starts.
let _transcribeController: AbortController | null = null
let _turn = 0 // the utterance being transcribed; a teardown moves it on, so a late answer changes nothing

// Issue #1371: Cooldown timer to prevent TTS echo from triggering VAD.
let _ttsCooldownTimer: ReturnType<typeof setTimeout> | null = null
// #12505: the cooldown must outlast the VAD silence-redemption window (now
// `silenceThreshold`), plus a margin, so buffered TTS echo has fully ended
// before mic input is accepted again. Computed per-resume from the live knob.
const _TTS_COOLDOWN_MARGIN_MS = 350

/** A message of the voice session in the user's language. */
function _say(key: string): string {
  return i18n.global.t(`chat.voice.session.${key}`)
}

function _generateId(): string {
  return `vb_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`
}

/** Return a helpful error when mic access is blocked by an untrusted cert (#1059). */
type MicMode = 'fullDuplex' | 'walkieTalkie' | 'handsFree'

/** #23383: translated mic-access error; the mode name is translated too. */
export function _getMicContextError(modeKey: MicMode): string {
  const mode = i18n.global.t(`chat.voice.${modeKey}`)
  if (canOpenMic()) return i18n.global.t('chat.voice.micRequired', { mode })
  return i18n.global.t('chat.voice.micUnavailable', { mode, origin: window.location.origin })
}

// ─── Voice WS (#6788: shared with useVoiceOutput, single owner) ──────────

function _subscribeVoice(): void {
  if (_voiceUnsubscribe) return
  const { subscribeVoiceMessages } = useVoiceOutput()
  _voiceUnsubscribe = subscribeVoiceMessages(_handleWsMessage)
}

function _unsubscribeVoice(): void {
  if (_voiceUnsubscribe) {
    _voiceUnsubscribe()
    _voiceUnsubscribe = null
  }
}

function _sendWs(data: Record<string, unknown>): void {
  // Fire-and-forget; sendVoiceFrame logs on failure.
  void useVoiceOutput().sendVoiceFrame(data)
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function _handleWsMessage(msg: any): void {
  // tts_audio playback is owned by useVoiceOutput; we only react to state.
  switch (msg.type) {
    case 'state':
      logger.debug('Server state:', msg.state)
      break
    case 'tts_start':
      state.value = 'speaking'
      break
    case 'tts_end':
      // Handled by isSpeaking watcher when audio queue drains
      break
    case 'error':
      logger.error('Server voice error:', msg.message)
      errorMessage.value = _say('serverError')
      break
    case 'pong':
      break
  }
}

// #6823: TTS completion has one handler, the module-level watcher below; a second one here resumed listening
// twice and skipped the hands-free cooldown.

// ─── Speaking over a reply (#1031, #16805) ───────────────

const _replies = createReplySlot({
  duck: (on) => useVoiceOutput().duckSpeech(on),
  silence: () => {
    useVoiceOutput().stopSpeaking()
    _sendWs({ type: 'barge_in' }) // the server drops the sentences it still holds
  },
})

const _spoken = createSpokenMemory() // what may come back through the microphone
const _heardOverReply = new WeakSet<Blob>() // clips kept for later that were spoken over a reply
const _openChat = (): string | null => useChatStore().currentSessionId

/** A sentence that stops in the middle waits here for the rest of it (#13105). */
const _hold = createTurnHold({
  send: (text) => {
    if (_recognition) _stopRecognition() // not for own recognition: a transcription in hand must survive
    _dispatchTranscript(text)
  },
  dropped: (words) => notifyHeldWordsDropped(words),
  mark: () => {
    const { currentSessionId, sessions } = useChatStore()
    const messages = sessions.find((s) => s.id === currentSessionId)?.messages ?? []
    return `${currentSessionId}:${messages.filter((m) => m.sender === 'user').length}`
  },
})

/** The words to send now; '' while they wait for the rest. Ending a walkie-talkie turn is the person's own act. */
function _wordsToSend(text: string): string {
  const whole = mode.value === 'walkie-talkie' ? text : _hold.take(text, spokenIn(prefLanguage.value || ''))
  // Words all the same: they interrupt a reply, and nothing is sent yet that would replace its turn.
  if (!whole && (_replies.overheard || _replies.following)) _replies.interrupt(_openChat())
  return whole
}

/** Let a reply that was spoken over go on, unless the person is still talking or more of their speech waits. */
function _goOn(): void {
  if (!_inSpeech && !_transcribing && !_hold.waiting) _replies.noise()
}

/** Full-duplex's own microphone heard a voice begin or end. It is sound so far: only words interrupt. */
function _onVoice(speaking: boolean): void {
  if (speaking) {
    if (state.value !== 'speaking' || _stoppedByHand) return
    _replies.sound()
    // The browser's recogniser hears only from its start; the detector has been running all along.
    const recogniser = _recognition ? null : browserRecogniser()
    if (recogniser) _startBrowserRecognition(recogniser)
  } else if (_replies.overheard && !_inSpeech) {
    if (_recognition) _recognition.stop() // it hands over what it heard, and its end lets the reply go on
    else if (!_transcribing) _replies.noise()
  }
}

async function _initVad(): Promise<void> {
  if (!micAccessAvailable.value) {
    errorMessage.value = _getMicContextError('fullDuplex')
    return
  }
  try {
    // #12505: the silence window comes from the single tolerance knob, as hands-free's does
    await openBargeInMonitor((rate) => _silenceMsToOffsetFrames(silenceThreshold.value, rate), _onVoice)
  } catch (e) {
    logger.error('VAD init failed:', e)
    // #1311: distinguish mic-denied from other init failures
    const err = e instanceof Error ? e : new Error(String(e))
    errorMessage.value = isMicRefusal(err) ? _getMicContextError('fullDuplex') : _say('fullDuplexInitFailed')
  }
}

// ─── Walkie-talkie: record one utterance (#1329) ────────

function _startRecording(): void {
  if (_recording) return // the browser is still asking for the microphone
  if (!micAccessAvailable.value) {
    errorMessage.value = _getMicContextError('walkieTalkie')
    return
  }
  if (!canRecord()) {
    errorMessage.value = _say('browserUnsupported')
    return
  }
  _recording = recordUtterance({
    started: () => {
      state.value = 'listening'
      errorMessage.value = '' // what an earlier turn said is over
      currentTranscript.value = ''
    },
    limitReached: () => {
      errorMessage.value = i18n.global.t('chat.voice.recordingLimit', { minutes: maxUtteranceMinutes() })
    },
    finished: (audio) => {
      _recording = null
      if (audio) _recogniseTurn(audio)
      else state.value = 'idle'
    },
    failed: (error) => {
      _recording = null
      logger.error('Microphone could not be opened:', error)
      errorMessage.value = isMicRefusal(error) ? _getMicContextError('walkieTalkie') : _say('micInitFailed')
      state.value = 'idle'
    },
  })
}

// ─── STT helper (shared across modes) ───────────────────

function _startListeningInternal(): void {
  if (state.value === 'listening' || _stoppedByHand) return
  if (!isActive.value || _recognition) return // one that is still starting counts as well

  const recogniser = browserRecogniser()
  if (recogniser) _startBrowserRecognition(recogniser)
  else if (mode.value === 'full-duplex') void _startSpeechDetector()
  else _startRecording()
}

/** Listen with the browser's own recogniser, which the user has chosen. */
function _startBrowserRecognition(recogniser: Recognition): void {
  _recognition = recogniser
  _stopAsked = false
  _recognition.continuous = mode.value === 'full-duplex'
  _recognition.interimResults = true
  _recognition.lang = browserLanguageTag(listenIn(shortLanguage()))

  _recognition.onstart = () => {
    if (!_replies.overheard) state.value = 'listening' // over a reply, only words change the state
    currentTranscript.value = ''
    _sendWs({ type: 'start_listening' })
  }

  _recognition.onresult = (event) => {
    let interim = ''
    let finalText = ''
    for (let i = event.resultIndex; i < event.results.length; i++) {
      const r = event.results[i]
      if (r.isFinal) {
        finalText += r[0].transcript
      } else {
        interim += r[0].transcript
      }
    }

    if (finalText && mode.value === 'full-duplex') {
      currentTranscript.value = ''
      const text = finalText.trim()
      _hold.quiet()
      if (_replies.overheard && _spoken.isEcho(text)) return _dropRecognisedEcho()
      const whole = text ? _wordsToSend(text) : ''
      if (whole) {
        _stopRecognition()
        _dispatchTranscript(whole)
      } else if (text) _awaitNextSpeech()
    } else if (finalText) {
      // Walkie-talkie: accumulate (onend sends)
      currentTranscript.value = finalText
    } else {
      currentTranscript.value = interim
      if (interim) _hold.speaking()
    }
  }

  _recognition.onend = () => {
    _hold.quiet()
    _replies.noise() // it ended with no words: a reply it was heard over goes on
    _sendWs({ type: 'stop_listening' })

    if (mode.value !== 'full-duplex') {
      const text = currentTranscript.value.trim()
      if (text) {
        _dispatchTranscript(text)
      } else {
        state.value = 'idle'
      }
    } else if (isActive.value && state.value === 'listening') {
      state.value = 'idle' // the restart below waits for it
      setTimeout(() => {
        if (state.value === 'idle' && mode.value === 'full-duplex') _startListeningInternal()
      }, 100)
    }
    if (_recognition === recogniser) _recognition = null
  }

  _recognition.onerror = (event) => {
    logger.error('Voice recognition error:', event.error)
    _hold.quiet()
    _recognition = null
    const over = _replies.overheard
    _replies.noise() // whatever went wrong, a reply it was heard over goes on
    if (over && event.error !== 'network' && event.error !== 'not-allowed') return
    if (event.error === 'not-allowed') {
      errorMessage.value = _say('micDenied')
      if (_replies.following) return // its end decides what listens next
    } else if (event.error === 'network') {
      // #1329: the browser's engine needs internet, AutoBot's own does not
      browserSpeechOffline()
      if (_replies.following) return // nothing listens over the reply; AutoBot's own starts after it
      if (_stopAsked) {
        // The turn is over: its end sends the words heard so far, and the microphone stays closed.
        if (!currentTranscript.value.trim()) errorMessage.value = _say('transcriptionFailed')
        state.value = 'idle'
        return
      }
      recogniser.onend = null // its end would reset the turn that starts here
      _sendWs({ type: 'stop_listening' })
      state.value = 'idle'
      _startListeningInternal()
      return
    } else if (event.error === 'no-speech') {
      if (mode.value === 'full-duplex' && isActive.value) {
        state.value = 'idle'
        setTimeout(() => { if (mode.value === 'full-duplex') _startListeningInternal() }, 200)
        return
      }
    } else if (event.error !== 'aborted') {
      errorMessage.value = _say('speechError')
    }
    state.value = 'idle'
  }

  try {
    _recognition.start()
  } catch (e) {
    logger.error('Voice recognition failed to start:', e)
    _stopRecognition()
    errorMessage.value = _say('speechError')
  }
}

function _stopRecognition(): void {
  if (_recognition) {
    // Silenced first: the end and the 'aborted' error it still reports belong to no turn any more.
    _recognition.onstart = _recognition.onresult = _recognition.onend = _recognition.onerror = null
    try { _recognition.abort() } catch { /* ignore */ }
    _recognition = null
    _sendWs({ type: 'stop_listening' })
  }
  _recording?.cancel()
  _recording = null
  _turn++
  _transcribing = false
  currentTranscript.value = ''
}

/** The browser's recogniser heard the reply itself: a new one listens once that is over. */
function _dropRecognisedEcho(): void {
  _stopRecognition()
  _replies.noise()
  if (state.value === 'listening') _resumeAutoListening()
}

/** #1371: for a while after TTS the detector's clips are its echo, unless they began over the reply. */
function _startCooldown(): void {
  if (_ttsCooldownTimer) clearTimeout(_ttsCooldownTimer)
  _ttsCooldownTimer = setTimeout(() => {
    _ttsCooldownTimer = null
  }, silenceThreshold.value + _TTS_COOLDOWN_MARGIN_MS)
}

/** Resume listening for auto modes (hands-free / full-duplex) after idle. */
function _resumeAutoListening(): void {
  state.value = 'idle'
  if (!isActive.value || _stoppedByHand) return
  if (_sileroVad) {
    // Issue #1371: TTS audio lingers in the Silero VAD buffer, and would be taken for the person's next turn.
    _startCooldown()
    state.value = 'listening'
  } else if (mode.value === 'full-duplex') {
    _startListeningInternal()
  }
}

// ─── The reply, spoken while it streams (#22987) ────────

/** A reply is over; a person still talking over it is listened to at once, without the echo cooldown. */
function _replyOver(): void {
  if (_replies.overheard) {
    state.value = 'listening'
    _startCooldown() // the clip begun over the reply is still taken; what follows it is not
  } else if (state.value === 'speaking' || state.value === 'processing') _resumeAutoListening()
}

function _followTurn(): ReplyFollower {
  const output = useVoiceOutput()
  const spoken = turnCode() // this reply's, whatever a later utterance is heard in (#20113)
  const reply: ReplyFollower = new ReplyFollower({
    messagesOf: (chatId) => useChatStore().sessions.find((s) => s.id === chatId)?.messages ?? [],
    bubbles,
    say: (sentence) => {
      _spoken.note(sentence)
      state.value = 'speaking'
      return spoken ? output.speakStreaming(sentence, spoken) : output.speakStreaming(sentence)
    },
    flush: () => output.flushStreaming(),
    busy: () => output.speechToCome(),
    ended: () => {
      _replies.release(reply)
      _replyOver()
    },
    replaced: () => {
      _replies.interrupt(null)
      _replyOver()
    },
  })
  _replies.take(reply)
  return reply
}

/** Process a finalized transcript: add bubble, send to LLM, speak the response as it arrives. */
function _dispatchTranscript(text: string): void {
  const controller = useChatController()

  // Words over a reply confirm the interruption (#16805). Nothing is cancelled: the send below replaces the turn
  // of the open chat, and another chat's turn is left to run.
  if (_replies.overheard || _replies.following) _replies.interrupt(null)
  transcriptReady()
  state.value = 'processing'
  _sendWs({ type: 'transcript', text, final: true })

  bubbles.value.push({
    id: _generateId(),
    sender: 'user',
    content: text,
    timestamp: Date.now(),
  })

  const reply = _followTurn()
  const said = turnOptions()
  controller.sendMessage(text, { use_knowledge: false, language: shortLanguage(), ...said }, (chatId, sent) => {
    rememberTurn(chatId, said.turn_language)
    reply.sent(chatId, sent)
  }).then(() => reply.finish()).catch((err) => {
    logger.error('Failed to send voice transcript:', err)
    errorMessage.value = _say('sendFailed')
    reply.finish() // what already arrived is spoken; the microphone opens after it
  })
}

// ─── Own recognition: speech detector and transcription (#1030) ───

/** The words in *audio*; a turn without any leaves a notice saying why (#23731). */
async function _transcribe(audio: Blob, turn: number): Promise<{ text: string; language?: TurnLanguage | null }> {
  _transcribeController?.abort()
  _transcribeController = new AbortController()
  const { text, notice, language } = await transcribeSpeech(audio, shortLanguage(), _transcribeController.signal, { previous: previousLanguage() })
  // A turn that was given up leaves only the link to a recording the server kept.
  if (turn !== _turn && !notice?.recordingId) return { text: '' }
  // A transcript that came back clears an earlier refusal, not the link to a queued recording.
  transcriptionNotices.value = notice
    ? withNotice(transcriptionNotices.value, notice)
    : linked(transcriptionNotices.value)
  return { text, language }
}

/** Transcribe one utterance and send it, unless the conversation was closed or changed mode meanwhile. */
function _recogniseTurn(audio: Blob): void {
  const heardAt = performance.now()
  const turn = ++_turn
  const overReply = _replies.overheard || _heardOverReply.has(audio)
  _transcribing = true
  _hold.transcribing()
  if (!_replies.overheard) state.value = 'processing' // over a reply, only words change the state
  _transcribe(audio, turn)
    .then(({ text, language }) => {
      if (turn !== _turn) return
      _transcribing = false
      if (!text || !isActive.value) _nothingHeard()
      else if (overReply && _spoken.isEcho(text)) {
        _nothingHeard()
        if (state.value === 'listening') _startCooldown() // the reply is over: its tail may follow
      } else {
        speechEnded(heardAt) // #21365: a cough over a reply must not replace the reply's record
        heardTurn(language ?? null)
        const whole = _wordsToSend(text)
        if (whole) _dispatchTranscript(whole)
        else _awaitNextSpeech() // held: the rest of the sentence is listened for
      }
      _recogniseNext()
    })
    .catch((err) => {
      if (turn !== _turn) return
      _transcribing = false
      logger.error('Transcription error:', err)
      errorMessage.value = _say('transcriptionFailed')
      _nothingHeard()
      _recogniseNext()
    })
}

/** Speech that ended while the one before was being transcribed is next (#13105). */
function _recogniseNext(): void {
  const next = _hold.next()
  if (next) _recogniseTurn(next)
}

/** No words: a reply that was spoken over goes on, else listening does. */
function _nothingHeard(): void {
  _hold.nothing()
  if (_replies.overheard) _goOn()
  else if (!_replies.following) _awaitNextSpeech()
}

/** Start Silero VAD, which finds each utterance for hands-free and full-duplex (#1030). */
async function _startSpeechDetector(): Promise<void> {
  if (_sileroVad) {
    state.value = 'listening'
    return
  }

  const modeKey: MicMode = mode.value === 'full-duplex' ? 'fullDuplex' : 'handsFree'
  if (!micAccessAvailable.value) {
    errorMessage.value = _getMicContextError(modeKey)
    state.value = 'idle'
    return
  }

  const run = ++_detectorRun
  state.value = 'listening'
  try {
    const { MicVAD } = await import('@ricky0123/vad-web')
    // Issue #1150: provide explicit asset paths so MicVAD can fetch its
    // ONNX model (silero_vad_legacy.onnx), worklet bundle, and WASM runtime
    // from the root of the frontend — these are copied to dist/ by the
    // vadAssetsPlugin in vite.config.ts.
    const detector = await MicVAD.new({
      baseAssetPath: '/',
      onnxWASMBasePath: '/',
      getStream: openMicStream, // with the microphone processing the user chose (#23312)
      resumeStream: openMicStream,
      positiveSpeechThreshold: 0.8,
      minSpeechMs: 150,
      // #12505: derive from the single silence-tolerance knob (was a
      // hardcoded 250ms that cut speech off on a natural pause).
      redemptionMs: _silenceMsToRedemptionMs(silenceThreshold.value),
      onSpeechStart: () => {
        _inSpeech = true
        _hold.speaking()
      },
      onVADMisfire: () => {
        _inSpeech = false
        _hold.quiet()
        _goOn()
      },
      onSpeechEnd: (audio: Float32Array) => {
        _handleVadSpeechEnd(audio)
      },
      onFrameProcessed: (probs) => {
        audioLevel.value = probs.isSpeech
      },
    })
    if (run !== _detectorRun) {
      detector.destroy() // stopped while it loaded: it must not keep the microphone open
      return
    }
    _sileroVad = detector
    _sileroVad.start()
    logger.debug('Silero VAD started:', modeKey)
  } catch (e) {
    if (run !== _detectorRun) return
    logger.error('Silero VAD init failed:', e)
    // #1311: distinguish mic-denied from ONNX/WASM init failures
    const err = e instanceof Error ? e : new Error(String(e))
    if (isMicRefusal(err)) {
      errorMessage.value = _getMicContextError(modeKey)
    } else if (modeKey === 'fullDuplex') {
      errorMessage.value = _say('fullDuplexInitFailed')
    } else if (
      typeof SharedArrayBuffer === 'undefined' ||
      err.message?.includes('SharedArrayBuffer')
    ) {
      errorMessage.value = _say('isolationRequired')
    } else {
      errorMessage.value = _say('handsFreeInitFailed')
    }
    state.value = 'idle'
  }
}

function _stopSpeechDetector(): void {
  _detectorRun++
  if (_sileroVad) {
    try { _sileroVad.destroy() } catch { /* ignore */ }
    _sileroVad = null
  }
  audioLevel.value = 0
}

/** A turn that produced nothing to send: with a detector running, listening goes on. */
function _awaitNextSpeech(): void {
  state.value = isActive.value && (_sileroVad || _recognition) ? 'listening' : 'idle'
}

/** Called by Silero VAD when speech ends: encode, transcribe, dispatch. */
function _handleVadSpeechEnd(audio: Float32Array): void {
  _inSpeech = false
  if (!isActive.value) return _hold.quiet()
  if (_transcribing) {
    // Kept for the rest of a sentence (#13105), or because it may be the words that interrupt (#16805).
    const clip = float32ToWav(audio, 16000)
    if (_replies.overheard) _heardOverReply.add(clip)
    return _hold.defer(clip, _replies.overheard || hasEndWords(spokenIn(prefLanguage.value || '')))
  }
  // Speech over a reply is taken whatever the state: its words decide whether it interrupts (#16805).
  // Issue #1371: Ignore VAD events during TTS cooldown to prevent echo loop.
  // Silero VAD captures TTS speaker audio via mic; without this guard the
  // captured audio would be transcribed and sent back to the LLM.
  if (!_replies.overheard && (state.value !== 'listening' || _ttsCooldownTimer)) return _hold.quiet()
  _recogniseTurn(float32ToWav(audio, 16000))
}

/** Test-only: reset module-level state to its initial values. */
export function _resetForTests(): void {
  state.value = 'idle'
  mode.value = 'walkie-talkie'
  currentTranscript.value = ''
  bubbles.value = []
  isActive.value = false
  errorMessage.value = ''
  transcriptionNotices.value = []
  silenceThreshold.value = DEFAULT_SILENCE_THRESHOLD_MS
  audioLevel.value = 0
  resetTurnLanguage()
  _recognition = null
  _voiceUnsubscribe = null
  closeBargeInMonitor()
  _replies.drop()
  _hold.drop()
  _spoken.clear()
  _stoppedByHand = false
  _inSpeech = false
  _transcribing = false
  _sileroVad = null
  _detectorRun++
  _recording = null
  _transcribeController = null
  _ttsCooldownTimer = null
}

// ─── Module-level watchers (#12153) ──────────────────────
// Registered ONCE at module load — NOT inside useVoiceConversation(). That
// function is invoked once per mounted caller (VoiceConversationPanel,
// VoiceConversationOverlay, ChatInterface); a watch() registered in its body
// added ANOTHER watcher on these module-singleton refs per mounted caller,
// so `_resumeAutoListening` (and the language handler) fired once PER
// mounted caller on every TTS-completion / language-preference change
// instead of once. `isSpeaking` / `language` are themselves module-singleton
// refs (useVoiceOutput.ts / usePreferences.ts), so resolving them here —
// like the `_realtimeVoice` singleton above (#7345) — is safe and stable
// for the app's lifetime.
const { isSpeaking } = useVoiceOutput()
const { language: prefLanguage } = usePreferences()

// #6823: the one end-of-audio handler, so listening resumes once. A followed reply ends by its follower (#22987):
// its audio stops between sentences, and a reply with no audio at all ends there too (#24406).
watch(isSpeaking, (speaking) => {
  if (!speaking && state.value === 'speaking' && !_replies.following) _resumeAutoListening()
})

// #23697: show a refused or lost realtime handshake in the voice error state
watch(_realtimeVoice.connectionState, (rtc) => { if (rtc === 'failed') errorMessage.value = _realtimeVoice.errorMessage.value }, { flush: 'sync' })
watch(_realtimeVoice.disconnectReason, (why) => { if (why) errorMessage.value = why }, { flush: 'sync' }) // #16326

// #1334: Update STT language when preference changes mid-conversation
watch(prefLanguage, (newLang) => {
  currentLanguage.value = newLang || 'en'
  preferredLanguageChanged(newLang)
  if (_recognition && state.value === 'listening') {
    _recognition.lang = browserLanguageTag(listenIn(newLang))
  }
  logger.debug('Language preference changed:', newLang)
})

// #20094: the user withdrew the browser's engine while it was listening: stop it now, go on with AutoBot's own
watch(browserSpeechChosen, (chosen) => {
  if (chosen || !_recognition) return
  _stopRecognition()
  _resumeAutoListening()
}, { flush: 'sync' }) // at once: a choice given back within the same step would otherwise pass unseen

// ─── Main composable ────────────────────────────────────

export function useVoiceConversation() {
  const { unlockAudio, stopSpeaking } = useVoiceOutput()

  const isListening = computed(() => state.value === 'listening')
  const isProcessing = computed(() => state.value === 'processing')

  const stateLabel = computed(() => {
    if (mode.value === 'realtime-webrtc') {
      const rtcState = _realtimeVoice.connectionState.value
      if (rtcState === 'connecting') return _say('connecting')
      if (rtcState === 'connected') return _say('realtimeReady')
      if (rtcState === 'failed') return _say('connectionFailed')
      return i18n.global.t('chat.voice.realtimeWebrtc')
    }
    const auto = mode.value === 'full-duplex' || mode.value === 'hands-free'
    switch (state.value) {
      case 'idle':
        return auto ? _say('ready') : i18n.global.t('chat.voice.hintTapToSpeak')
      case 'listening': return _say('listening')
      case 'processing': return i18n.global.t('chat.voice.hintProcessing')
      case 'speaking':
        return _say(mode.value === 'full-duplex' ? 'speakingInterrupt' : 'speaking')
      default: return ''
    }
  })

  async function activate(): Promise<void> {
    isActive.value = true
    _stoppedByHand = false
    state.value = 'idle'
    bubbles.value = []
    errorMessage.value = ''
    shortLanguage()
    languageNotice.value = null
    unlockAudio()

    _subscribeVoice()
    if (mode.value === 'full-duplex') {
      await _initVad()
      if (mode.value === 'full-duplex') _startListeningInternal()
    } else if (mode.value === 'hands-free') {
      await _startSpeechDetector()
    } else if (mode.value === 'realtime-webrtc') {
      await _realtimeVoice.connect()
    }
    logger.debug('Voice conversation activated, mode:', mode.value)
  }

  function deactivate(): void {
    _hold.drop()
    _replies.drop()
    _stopRecognition()
    _stopSpeechDetector()
    _unsubscribeVoice()
    closeBargeInMonitor()
    stopSpeaking()
    if (_ttsCooldownTimer) { clearTimeout(_ttsCooldownTimer); _ttsCooldownTimer = null }
    if (mode.value === 'realtime-webrtc') {
      _realtimeVoice.disconnect()
    }
    isActive.value = false
    state.value = 'idle'
    currentTranscript.value = ''
    logger.debug('Voice conversation deactivated')
  }

  function startListening(): void {
    // Realtime has a live connection of its own: a recording beside it would be answered twice (#20094).
    if (mode.value === 'realtime-webrtc') return _realtimeVoice.connectIfClosed(() => { errorMessage.value = '' }) // #9025
    _stoppedByHand = false
    if (state.value === 'speaking') { // a tap interrupts at once (#16805)
      _replies.interrupt(_openChat())
      if (_recognition) _stopRecognition() // one started to hear what a sound was: a new one starts below
      state.value = 'idle'
    }
    if (state.value !== 'idle') return
    unlockAudio()
    if (mode.value === 'hands-free') {
      _startSpeechDetector()
    } else {
      _startListeningInternal()
    }
  }

  function stopListening(): void {
    if (_recording) {
      _recording.finish()
    } else if (_recognition && mode.value !== 'full-duplex') {
      _stopAsked = true
      _recognition.stop()
    } else {
      _stopRecognition() // silenced, because the end of a full-duplex recogniser starts the next one
      _stopSpeechDetector()
      _stoppedByHand = true
      _replies.noise()
      state.value = 'idle'
      _hold.flush() // the person ended the turn: what was held is sent
    }
  }

  function toggleListening(): void {
    if (state.value === 'listening') {
      stopListening()
    } else if (state.value === 'idle' || state.value === 'speaking') {
      startListening()
    }
  }

  function setMode(newMode: ConversationMode): void {
    if (mode.value === newMode) return
    const wasActive = isActive.value

    // Issue #1149: clear stale errors from the previous mode
    errorMessage.value = ''
    _stoppedByHand = false

    if (wasActive) {
      _hold.drop()
      _replies.drop()
      _stopRecognition()
      _stopSpeechDetector()
      closeBargeInMonitor()
      stopSpeaking()
      if (_ttsCooldownTimer) { clearTimeout(_ttsCooldownTimer); _ttsCooldownTimer = null }
      if (mode.value === 'realtime-webrtc') {
        _realtimeVoice.disconnect()
      }
      state.value = 'idle'
      currentTranscript.value = ''
    }

    mode.value = newMode

    if (wasActive && newMode === 'full-duplex') {
      _subscribeVoice()
      // The mode may have changed again while the microphone opened: only full-duplex starts without a tap.
      _initVad().then(() => { if (mode.value === 'full-duplex') _startListeningInternal() })
    } else if (wasActive && newMode === 'hands-free') {
      _startSpeechDetector()
    } else if (wasActive && newMode === 'realtime-webrtc') {
      void _realtimeVoice.connect()
    }
    logger.debug('Mode switched to:', newMode)
  }

  function cleanup(): void {
    deactivate()
  }

  const { wsConnected } = useVoiceOutput()

  return {
    state,
    mode,
    // #9724: VoiceConversationPanel renders the full-duplex WS indicator from
    // this composable — expose the shared voice-output WS state.
    wsConnected,
    currentTranscript,
    currentLanguage,
    bubbles,
    isActive,
    errorMessage,
    transcriptionNotices,
    dismissNotice: (notice: TranscriptionNotice) => {
      transcriptionNotices.value = transcriptionNotices.value.filter((n) => n !== notice)
    },
    audioLevel,
    silenceThreshold,
    micAccessAvailable,
    isListening,
    isProcessing,
    stateLabel,
    realtimeConnectionState: _realtimeVoice.connectionState,
    activate,
    deactivate,
    startListening,
    stopListening,
    toggleListening,
    setMode,
    cleanup,
  }
}
