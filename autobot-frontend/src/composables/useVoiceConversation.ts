// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * useVoiceConversation.ts - Voice conversation state machine (#1029, #1030, #1031)
 * Manages walkie-talkie, hands-free, and full-duplex voice conversation modes.
 * Every mode but realtime recognises speech with AutoBot's own model; walkie-talkie and full-duplex use the
 * browser's recogniser instead only when allowed (#24219) and chosen by the user (#20094).
 * Hands-free and full-duplex find each utterance with Silero VAD (#1030).
 * Full-duplex adds WebSocket signaling + AudioWorklet VAD for barge-in (#1031).
 */

import { ref, computed, watch } from 'vue'
import type { ChatMessage } from '@/stores/useChatStore'
import { useVoiceOutput } from '@/composables/useVoiceOutput'
import { useVoiceProfiles } from '@/composables/useVoiceProfiles'
import { useRealtimeVoice } from '@/composables/useRealtimeVoice'
import { useChatController } from '@/models/controllers'
import { useChatStore } from '@/stores/useChatStore'
import { usePreferences } from '@/composables/usePreferences'
import { createLogger } from '@/utils/debugUtils'
import { canOpenMic, openMicStream } from '@/composables/micCapture'
import { browserLanguageTag, browserRecogniser, browserSpeechOffline, browserSpeechPermitted, type Recognition } from '@/composables/browserSpeech'
import { canRecord, isMicRefusal, maxUtteranceMinutes, recordUtterance, transcribeSpeech, type UtteranceRecording } from '@/composables/localSpeech'
import { type TranscriptionNotice, linked, withNotice } from '@/composables/transcriber/queuedTranscription'
import { shapeForSpeech } from '@/utils/ttsSentences'
import i18n from '@/i18n'
import { float32ToWav } from '@/utils/float32ToWav'
import { stripProtocolTagsForSpeech } from '@/utils/llmProtocolTags'

const logger = createLogger('useVoiceConversation')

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
const mode = ref<ConversationMode>('walkie-talkie')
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
// Silence tolerance is the SINGLE user-facing knob for end-of-turn
// endpointing (#12505). It is the "silence" slider in
// VoiceConversationPanel / VoiceConversationOverlay (range 500-3000ms) and
// now actually drives every endpointer: the Silero VAD `redemptionMs`
// (hands-free) and the AudioWorklet silence window (full-duplex). It was
// previously dead config while the real endpointers used a hardcoded 250ms
// (Silero) / ~21ms (worklet), cutting speech off on a natural pause. 800ms
// lets a conversational half-second pause through while still ending on a
// real stop.
export const DEFAULT_SILENCE_THRESHOLD_MS = 800
const MIN_SILENCE_THRESHOLD_MS = 500
const MAX_SILENCE_THRESHOLD_MS = 3000
const silenceThreshold = ref(DEFAULT_SILENCE_THRESHOLD_MS)
const audioLevel = ref(0)

let _recognition: Recognition | null = null // from start() to its end, so there is never a second one
let _stopAsked = false // the user ended the turn; the recogniser has not reported its end yet
let _voiceUnsubscribe: (() => void) | null = null
let _vadAudioCtx: AudioContext | null = null
let _vadRun = 0 // counts teardowns, so a microphone that opens after one is closed again
let _vadNode: AudioWorkletNode | null = null
let _micStream: MediaStream | null = null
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

// Response message types that should be spoken (skip thoughts/planning/debug)
const _SPEAKABLE_TYPES = new Set(['response', 'message'])

// Max chars to send to TTS — Pocket TTS at ~200ms/chunk (#1054)
const _MAX_SPEECH_CHARS = 2000

// AudioWorklet render quantum is fixed at 128 samples (#1031); one VAD
// silence "frame" therefore lasts 128/sampleRate seconds.
const _WORKLET_FRAME_SAMPLES = 128

/**
 * Map the silence-tolerance knob (ms) to the Silero VAD `redemptionMs`
 * (frames-of-silence-before-end), clamped to the supported slider range.
 * Single source of truth for end-of-turn tolerance (#12505).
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

/** Strip tool-call markup, shape for speech, and truncate to a TTS-safe length. */
export function _sanitizeForSpeech(text: string): string {
  // #18065: markup goes by PARSING — every regex form was defeatable and
  // `/<[^>]+>/g` ate prose (`a < b and c > d` -> `a  d`). Raw-text containers
  // (`textarea`, `xmp`, `iframe`, `noembed`, `noframes`) hold their contents as
  // TEXT, so a `<script>` inside one is no ELEMENT and was spoken literally.
  const withoutMarkers = stripProtocolTagsForSpeech(text)
  const parsed = new DOMParser().parseFromString(withoutMarkers, 'text/html')
  parsed
    .querySelectorAll('script, style, noscript, template, textarea, xmp, iframe, noembed, noframes')
    .forEach((el) => el.remove())
  let clean = parsed.body?.textContent ?? ''
  // #13102: markdown, URLs, paths and fenced code are shaped for speech
  clean = shapeForSpeech(clean, {
    url: i18n.global.t('voice.speech.url'),
    path: i18n.global.t('voice.speech.path'),
  })
  if (clean.length <= _MAX_SPEECH_CHARS) return clean
  const truncated = clean.slice(0, _MAX_SPEECH_CHARS)
  const lastBreak = Math.max(
    truncated.lastIndexOf('. '),
    truncated.lastIndexOf('! '),
    truncated.lastIndexOf('? '),
  )
  return lastBreak > 50 ? truncated.slice(0, lastBreak + 1) : truncated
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

// #6823: `_onSpeakingDone` was a near-duplicate of `_resumeAutoListening`
// (no hands-free cooldown timer). The single factory-level watcher now
// uses `_resumeAutoListening` directly — removing this function eliminates
// the path that was missing the cooldown and double-triggering listening
// resumes when both watchers fired. Walkie-talkie semantics preserved:
// `_resumeAutoListening` no-ops on inactive sessions and on walkie-talkie
// (only resumes for full-duplex / hands-free per existing logic).

// ─── AudioWorklet VAD helpers ────────────────────────────

async function _initVad(): Promise<void> {
  if (_vadAudioCtx) return

  if (!micAccessAvailable.value) {
    errorMessage.value = _getMicContextError('fullDuplex')
    return
  }

  const run = _vadRun
  try {
    const stream = await openMicStream()
    if (run !== _vadRun) return stream.getTracks().forEach((t) => t.stop())
    _micStream = stream
    const context = new AudioContext()
    _vadAudioCtx = context
    await context.audioWorklet.addModule('/audio-vad-processor.js')
    if (run !== _vadRun) return // the teardown closed both; a later start has its own

    const source = context.createMediaStreamSource(stream)
    _vadNode = new AudioWorkletNode(context, 'vad-processor', {
      // #12505: derive the worklet silence window from the single
      // tolerance knob so full-duplex barge-in endpointing matches
      // hands-free (was a hardcoded ~21ms cutoff).
      processorOptions: {
        offsetFrames: _silenceMsToOffsetFrames(
          silenceThreshold.value,
          context.sampleRate,
        ),
      },
    })

    _vadNode.port.onmessage = (event) => {
      const { speaking } = event.data
      if (speaking && state.value === 'speaking') {
        _handleBargeIn()
      }
    }

    source.connect(_vadNode)
    logger.debug('VAD AudioWorklet initialized')
  } catch (e) {
    if (run !== _vadRun) return // torn down while it was set up
    logger.error('VAD init failed:', e)
    // #1311: distinguish mic-denied from other init failures
    const err = e instanceof Error ? e : new Error(String(e))
    errorMessage.value = isMicRefusal(err) ? _getMicContextError('fullDuplex') : _say('fullDuplexInitFailed')
  }
}

function _teardownVad(): void {
  _vadRun++
  if (_vadNode) {
    _vadNode.disconnect()
    _vadNode = null
  }
  if (_vadAudioCtx) {
    _vadAudioCtx.close().catch((err) => { logger.warn('Audio context close failed: %s', err) })
    _vadAudioCtx = null
  }
  if (_micStream) {
    _micStream.getTracks().forEach((t) => t.stop())
    _micStream = null
  }
}

function _handleBargeIn(): void {
  logger.debug('Barge-in detected')
  const { stopSpeaking } = useVoiceOutput()
  stopSpeaking()
  _sendWs({ type: 'barge_in' })
  state.value = 'idle'
  _startListeningInternal()
}

// ─── Language helper (#1329, #1334) ──────────────────────

/** Current language code exposed for UI indicators (#1334). */
const currentLanguage = ref('en')

function _getShortLanguage(): string {
  const { language } = usePreferences()
  const lang = language.value || 'en'
  currentLanguage.value = lang
  return lang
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
  if (state.value === 'listening') return
  if (!isActive.value || _recognition) return // one that is still starting counts as well

  const recogniser = browserRecogniser()
  if (recogniser) _startBrowserRecognition(recogniser)
  else if (mode.value === 'full-duplex') void _startSpeechDetector()
  else _startRecording()
}

/** Listen with the browser's own recogniser, which is allowed and chosen. */
function _startBrowserRecognition(recogniser: Recognition): void {
  _recognition = recogniser
  _stopAsked = false
  _recognition.continuous = mode.value === 'full-duplex'
  _recognition.interimResults = true
  _recognition.lang = browserLanguageTag(_getShortLanguage())

  _recognition.onstart = () => {
    state.value = 'listening'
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
      if (text) {
        _stopRecognition()
        _dispatchTranscript(text)
      }
    } else if (finalText) {
      // Walkie-talkie: accumulate (onend sends)
      currentTranscript.value = finalText
    } else {
      currentTranscript.value = interim
    }
  }

  _recognition.onend = () => {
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
    _recognition = null
    if (event.error === 'not-allowed') {
      errorMessage.value = _say('micDenied')
    } else if (event.error === 'network') {
      // #1329: the browser's engine needs internet, AutoBot's own does not
      browserSpeechOffline()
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
  currentTranscript.value = ''
}

/** Resume listening for auto modes (hands-free / full-duplex) after idle. */
function _resumeAutoListening(): void {
  state.value = 'idle'
  if (!isActive.value) return
  if (_sileroVad) {
    // Issue #1371: Start a cooldown before accepting VAD events.
    // TTS audio lingers in the Silero VAD buffer; without this delay the
    // VAD fires onSpeechEnd with captured speaker audio immediately after
    // state becomes 'listening', creating an echo feedback loop.
    _ttsCooldownTimer = setTimeout(() => {
      _ttsCooldownTimer = null
    }, silenceThreshold.value + _TTS_COOLDOWN_MARGIN_MS)
    state.value = 'listening'
  } else if (mode.value === 'full-duplex') {
    _startListeningInternal()
  }
}

/** Process a finalized transcript: add bubble, send to LLM, speak response. */
function _dispatchTranscript(text: string): void {
  const store = useChatStore()
  const controller = useChatController()
  const { speakStreaming, flushStreaming } = useVoiceOutput()

  state.value = 'processing'
  _sendWs({ type: 'transcript', text, final: true })

  bubbles.value.push({
    id: _generateId(),
    sender: 'user',
    content: text,
    timestamp: Date.now(),
  })

  const lang = _getShortLanguage()
  controller.sendMessage(text, {
    use_knowledge: false,
    language: lang,
  }).then(() => {
    const session = store.sessions.find(
      (s) => s.id === store.currentSessionId,
    )
    const msgs: ChatMessage[] = session?.messages ?? []
    let response: string | null = null
    for (let i = msgs.length - 1; i >= 0; i--) {
      const m = msgs[i]
      if (m.sender !== 'assistant' || !m.content) continue
      if (m.type && !_SPEAKABLE_TYPES.has(m.type)) continue
      response = m.content
      break
    }

    if (!response || !isActive.value) {
      _resumeAutoListening()
      return
    }

    bubbles.value.push({
      id: _generateId(),
      sender: 'assistant',
      content: response,
      timestamp: Date.now(),
    })

    const speechText = _sanitizeForSpeech(response)
    if (!speechText) {
      _resumeAutoListening()
      return
    }

    const { wsConnected: voiceWsConnected } = useVoiceOutput()
    if (mode.value === 'full-duplex' && voiceWsConnected.value) {
      const { effectiveVoiceId } = useVoiceProfiles()
      _sendWs({ type: 'speak', text: speechText, voice_id: effectiveVoiceId.value })
    } else {
      // Use streaming TTS for walkie-talkie and hands-free (#1319)
      state.value = 'speaking'
      speakStreaming(speechText)
      flushStreaming()
      // #6823: removed local one-shot `watch(isSpeaking, ...)` here.
      // The module-level watcher (#12153, defined above this function) is
      // the single source of truth for TTS-completion handling — pre-fix
      // this duplicate caused both `_resumeAutoListening` AND
      // `_onSpeakingDone` to fire on every walkie-talkie/hands-free TTS
      // burst, double-triggering the hands-free TTS cooldown timer and
      // bouncing state through 'idle' → 'listening' → 'idle' → 'listening'.
    }
  }).catch((err) => {
    logger.error('Failed to send voice transcript:', err)
    errorMessage.value = _say('sendFailed')
    _resumeAutoListening()
  })
}

// ─── Own recognition: speech detector and transcription (#1030) ───

/** The words in *audio*; a turn without any leaves a notice saying why (#23731). */
async function _transcribe(audio: Blob, turn: number): Promise<string> {
  _transcribeController?.abort()
  _transcribeController = new AbortController()
  const { text, notice } = await transcribeSpeech(audio, _getShortLanguage(), _transcribeController.signal)
  // A turn that was given up leaves only the link to a recording the server kept.
  if (turn !== _turn && !notice?.recordingId) return ''
  // A transcript that came back clears an earlier refusal, not the link to a queued recording.
  transcriptionNotices.value = notice
    ? withNotice(transcriptionNotices.value, notice)
    : linked(transcriptionNotices.value)
  return text
}

/** Transcribe one utterance and send it, unless the conversation was closed or changed mode meanwhile. */
function _recogniseTurn(audio: Blob): void {
  const turn = ++_turn
  state.value = 'processing'
  _transcribe(audio, turn)
    .then((text) => {
      if (turn !== _turn) return
      if (text && isActive.value) _dispatchTranscript(text)
      else _awaitNextSpeech()
    })
    .catch((err) => {
      if (turn !== _turn) return
      logger.error('Transcription error:', err)
      errorMessage.value = _say('transcriptionFailed')
      _awaitNextSpeech()
    })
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
  state.value = isActive.value && _sileroVad ? 'listening' : 'idle'
}

/** Called by Silero VAD when speech ends: encode, transcribe, dispatch. */
function _handleVadSpeechEnd(audio: Float32Array): void {
  if (!isActive.value || state.value !== 'listening') return
  // Issue #1371: Ignore VAD events during TTS cooldown to prevent echo loop.
  // Silero VAD captures TTS speaker audio via mic; without this guard the
  // captured audio would be transcribed and sent back to the LLM.
  if (_ttsCooldownTimer) return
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
  currentLanguage.value = 'en'
  _recognition = null
  _voiceUnsubscribe = null
  _vadAudioCtx = null
  _vadNode = null
  _micStream = null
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

// #6823: the one TTS-completion handler; `_resumeAutoListening` sets the
// hands-free TTS cooldown timer exactly once per burst.
watch(isSpeaking, (speaking) => {
  if (!speaking && state.value === 'speaking') {
    _resumeAutoListening()
  }
})

// #23697: show a refused or lost realtime handshake in the voice error state
watch(_realtimeVoice.connectionState, (rtc) => { if (rtc === 'failed') errorMessage.value = _realtimeVoice.errorMessage.value }, { flush: 'sync' })
watch(_realtimeVoice.disconnectReason, (why) => { if (why) errorMessage.value = why }, { flush: 'sync' }) // #16326

// #1334: Update STT language when preference changes mid-conversation
watch(prefLanguage, (newLang) => {
  currentLanguage.value = newLang || 'en'
  if (_recognition && state.value === 'listening') {
    _recognition.lang = browserLanguageTag(newLang)
  }
  logger.debug('Language preference changed:', newLang)
})

// #20094, #24219: the browser's engine was withdrawn while listening: stop it now, go on with AutoBot's own
watch(browserSpeechPermitted, (permitted) => {
  if (permitted || !_recognition) return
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
    state.value = 'idle'
    bubbles.value = []
    errorMessage.value = ''
    currentLanguage.value = _getShortLanguage()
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
    _stopRecognition()
    _stopSpeechDetector()
    _unsubscribeVoice()
    _teardownVad()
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
    if (state.value === 'speaking' && mode.value === 'full-duplex') {
      _handleBargeIn()
      return
    }
    if (mode.value === 'realtime-webrtc') _realtimeVoice.connectIfClosed(() => { errorMessage.value = '' }) // #9025
    if (state.value !== 'idle' || mode.value === 'realtime-webrtc') return // never a recording beside it (#20094)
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
      state.value = 'idle'
    }
  }

  function toggleListening(): void {
    if (state.value === 'listening') {
      stopListening()
    } else if (state.value === 'idle') {
      startListening()
    } else if (
      state.value === 'speaking' && mode.value === 'full-duplex'
    ) {
      _handleBargeIn()
    }
  }

  function setMode(newMode: ConversationMode): void {
    if (mode.value === newMode) return
    const wasActive = isActive.value

    // Issue #1149: clear stale errors from the previous mode
    errorMessage.value = ''

    if (wasActive) {
      _stopRecognition()
      _stopSpeechDetector()
      _teardownVad()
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
