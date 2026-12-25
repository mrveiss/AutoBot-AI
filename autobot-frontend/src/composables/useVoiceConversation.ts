// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * useVoiceConversation.ts - Voice conversation state machine (#1029, #1030, #1031)
 * Manages walkie-talkie, hands-free, and full-duplex voice conversation modes.
 * Hands-free uses Silero VAD + server-side Whisper transcription (#1030).
 * Full-duplex uses WebSocket signaling + AudioWorklet VAD for barge-in (#1031).
 */

import { ref, computed, watch } from 'vue'
import type { ChatMessage } from '@/stores/useChatStore'
import { useVoiceOutput } from '@/composables/useVoiceOutput'
import { useVoiceProfiles } from '@/composables/useVoiceProfiles'
import { useRealtimeVoice } from '@/composables/useRealtimeVoice'
import { useChatController } from '@/models/controllers'
import { useChatStore } from '@/stores/useChatStore'
import { usePreferences } from '@/composables/usePreferences'
import { getApiBase } from '@/config/ssot-config'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { createLogger } from '@/utils/debugUtils'
import { canOpenMic, openMicStream } from '@/composables/micCapture'
import {
  isQueuedAnswer,
  queuedNotice,
  refusalNotice,
  type TranscriptionNotice,
} from '@/composables/transcriber/queuedTranscription'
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
// Realtime WebRTC singleton (#7345) — lazy-initialised on first use
const _realtimeVoice = useRealtimeVoice()
const currentTranscript = ref('')
const bubbles = ref<VoiceBubble[]>([])
const isActive = ref(false)
const errorMessage = ref('')
// #23731: a recording that has no transcript yet, or was refused. A queued one stays until dismissed.
const transcriptionNotice = ref<TranscriptionNotice | null>(null)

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

// eslint-disable-next-line @typescript-eslint/no-explicit-any
let _recognition: any = null
let _voiceUnsubscribe: (() => void) | null = null
let _vadAudioCtx: AudioContext | null = null
let _vadNode: AudioWorkletNode | null = null
let _micStream: MediaStream | null = null
// eslint-disable-next-line @typescript-eslint/no-explicit-any
let _sileroVad: any = null
let _whisperFallback = false // #1329: true when browser STT unavailable (airgapped)
let _fallbackRecorder: MediaRecorder | null = null
let _fallbackStream: MediaStream | null = null
// AbortController for transcription requests — aborts in-flight call when new recording starts.
let _transcribeController: AbortController | null = null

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
function _say(key: string, params: Record<string, string> = {}): string {
  return i18n.global.t(`chat.voice.session.${key}`, params)
}

/** A failure message that keeps the error's own detail, for whoever has to report it. */
function _sayFailed(key: string, detail?: string): string {
  return _say(key, { error: detail || _say('unknownError') })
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
      errorMessage.value = msg.message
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

  try {
    _micStream = await openMicStream()
    _vadAudioCtx = new AudioContext()
    await _vadAudioCtx.audioWorklet.addModule('/audio-vad-processor.js')

    const source = _vadAudioCtx.createMediaStreamSource(_micStream)
    _vadNode = new AudioWorkletNode(_vadAudioCtx, 'vad-processor', {
      // #12505: derive the worklet silence window from the single
      // tolerance knob so full-duplex barge-in endpointing matches
      // hands-free (was a hardcoded ~21ms cutoff).
      processorOptions: {
        offsetFrames: _silenceMsToOffsetFrames(
          silenceThreshold.value,
          _vadAudioCtx.sampleRate,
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
    logger.error('VAD init failed:', e)
    // #1311: distinguish mic-denied from other init failures
    const err = e instanceof Error ? e : new Error(String(e))
    if (err.name === 'NotAllowedError' || err.name === 'NotFoundError') {
      errorMessage.value = _getMicContextError('fullDuplex')
    } else {
      errorMessage.value = _sayFailed('fullDuplexInitFailed', err.message)
    }
  }
}

function _teardownVad(): void {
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

/** Map short language codes to BCP-47 tags for browser SpeechRecognition. */
const _LANG_TO_BCP47: Record<string, string> = {
  en: 'en-US', de: 'de-DE', fr: 'fr-FR', es: 'es-ES',
  it: 'it-IT', pt: 'pt-BR', nl: 'nl-NL', ru: 'ru-RU',
  ja: 'ja-JP', ko: 'ko-KR', zh: 'zh-CN', ar: 'ar-SA',
  hi: 'hi-IN', pl: 'pl-PL', cs: 'cs-CZ', sv: 'sv-SE',
  da: 'da-DK', fi: 'fi-FI', nb: 'nb-NO', lv: 'lv-LV',
  lt: 'lt-LT', et: 'et-EE', uk: 'uk-UA', tr: 'tr-TR',
}

/** Current language code exposed for UI indicators (#1334). */
const currentLanguage = ref('en')

function _getSttLanguage(): string {
  const { language } = usePreferences()
  const lang = language.value || 'en'
  currentLanguage.value = lang
  return _LANG_TO_BCP47[lang] || lang
}

function _getShortLanguage(): string {
  const { language } = usePreferences()
  const lang = language.value || 'en'
  currentLanguage.value = lang
  return lang
}

// ─── Whisper fallback for airgapped mode (#1329) ────────

async function _startWhisperFallback(): Promise<void> {
  if (state.value === 'listening') return
  if (!isActive.value) return

  if (!micAccessAvailable.value) {
    errorMessage.value = _getMicContextError('walkieTalkie')
    return
  }

  try {
    _fallbackStream = await openMicStream()
    _fallbackRecorder = new MediaRecorder(_fallbackStream, {
      mimeType: MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
        ? 'audio/webm;codecs=opus'
        : 'audio/webm',
    })
    const chunks: Blob[] = []

    _fallbackRecorder.ondataavailable = (e) => {
      if (e.data.size > 0) chunks.push(e.data)
    }

    _fallbackRecorder.onstop = () => {
      const blob = new Blob(chunks, { type: 'audio/webm' })
      _fallbackStream?.getTracks().forEach((t) => t.stop())
      _fallbackStream = null
      if (!isActive.value || blob.size === 0) {
        state.value = 'idle'
        return
      }
      state.value = 'processing'
      _transcribeAudioWithLanguage(blob)
        .then((text) => {
          if (text) {
            _dispatchTranscript(text)
          } else {
            state.value = 'idle'
          }
        })
        .catch((err) => {
          if (err instanceof DOMException && err.name === 'AbortError') { state.value = 'idle'; return }
          logger.error('Whisper fallback transcription error:', err)
          errorMessage.value = _say('transcriptionFailed')
          state.value = 'idle'
        })
    }

    _fallbackRecorder.start()
    state.value = 'listening'
    currentTranscript.value = ''
    logger.debug('Whisper fallback recording started')
  } catch (e) {
    const err = e instanceof Error ? e : new Error(String(e))
    logger.error('Whisper fallback mic init failed:', err)
    if (err.name === 'NotAllowedError' || err.name === 'NotFoundError') {
      errorMessage.value = _getMicContextError('walkieTalkie')
    } else {
      errorMessage.value = _sayFailed('micInitFailed', err.message)
    }
    state.value = 'idle'
  }
}

function _stopWhisperFallback(): void {
  if (_fallbackRecorder && _fallbackRecorder.state !== 'inactive') {
    _fallbackRecorder.stop()
  }
  _fallbackRecorder = null
}

// ─── STT helper (shared across modes) ───────────────────

function _startListeningInternal(): void {
  if (state.value === 'listening') return
  if (!isActive.value) return

  // #1329: If browser STT failed previously (airgapped), use Whisper fallback
  if (_whisperFallback) {
    _startWhisperFallback()
    return
  }

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const w = window as any
  const Ctor = w.SpeechRecognition ?? w.webkitSpeechRecognition
  if (!Ctor) {
    errorMessage.value = _say('browserUnsupported')
    return
  }

  _recognition = new Ctor()
  _recognition.continuous = mode.value === 'full-duplex'
  _recognition.interimResults = true
  _recognition.lang = _getSttLanguage()

  _recognition.onstart = () => {
    state.value = 'listening'
    currentTranscript.value = ''
    _sendWs({ type: 'start_listening' })
  }

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  _recognition.onresult = (event: any) => {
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
        try { _recognition?.abort() } catch { /* ok */ }
        _recognition = null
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
      setTimeout(() => {
        if (isActive.value && state.value === 'idle') {
          _startListeningInternal()
        }
      }, 100)
    }
    _recognition = null
  }

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  _recognition.onerror = (event: any) => {
    logger.error('Voice recognition error:', event.error)
    _recognition = null
    if (event.error === 'not-allowed') {
      errorMessage.value = _say('micDenied')
    } else if (event.error === 'network') {
      // #1329: Browser STT needs internet — fall back to local Whisper
      logger.warn('Browser STT network error — switching to Whisper fallback')
      _whisperFallback = true
      _startWhisperFallback()
      return
    } else if (event.error === 'no-speech') {
      if (mode.value === 'full-duplex' && isActive.value) {
        state.value = 'idle'
        setTimeout(() => _startListeningInternal(), 200)
        return
      }
    } else if (event.error !== 'aborted') {
      errorMessage.value = _sayFailed('speechError', event.error)
    }
    state.value = 'idle'
  }

  _recognition.start()
}

function _stopRecognition(): void {
  if (_recognition) {
    try { _recognition.abort() } catch { /* ignore */ }
    _recognition = null
  }
  _stopWhisperFallback()
  currentTranscript.value = ''
}

/** Resume listening for auto modes (hands-free / full-duplex) after idle. */
function _resumeAutoListening(): void {
  state.value = 'idle'
  if (!isActive.value) return
  if (mode.value === 'full-duplex') {
    _startListeningInternal()
  } else if (mode.value === 'hands-free' && _sileroVad) {
    // Issue #1371: Start a cooldown before accepting VAD events.
    // TTS audio lingers in the Silero VAD buffer; without this delay the
    // VAD fires onSpeechEnd with captured speaker audio immediately after
    // state becomes 'listening', creating an echo feedback loop.
    _ttsCooldownTimer = setTimeout(() => {
      _ttsCooldownTimer = null
    }, silenceThreshold.value + _TTS_COOLDOWN_MARGIN_MS)
    state.value = 'listening'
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

// ─── Hands-free VAD helpers (#1030) ─────────────────────

/** POST audio blob to /api/voice/transcribe → { text, confidence } (#1329). */
async function _transcribeAudioWithLanguage(
  blob: Blob,
  filename = 'speech.wav',
): Promise<string> {
  const form = new FormData()
  form.append('audio', blob, filename)
  const lang = _getShortLanguage()
  if (lang) form.append('language', lang)
  _transcribeController?.abort()
  _transcribeController = new AbortController()
  const res = await fetchWithAuth(`${getApiBase()}/voice/transcribe`, { // fetchWithAuth retained: FormData audio body + AbortController signal — exempt (#6256)
    method: 'POST',
    body: form,
    signal: _transcribeController.signal,
  })
  if (!res.ok) {
    logger.warn('Transcribe failed:', res.status)
    transcriptionNotice.value = refusalNotice(res.status, await res.json().catch(() => null))
    return ''
  }
  const data = await res.json()
  if (isQueuedAnswer(data)) {
    transcriptionNotice.value = queuedNotice(data)
    return ''
  }
  // A transcript that came back clears an earlier refusal, not the link to a queued recording.
  if (transcriptionNotice.value?.tone === 'error') transcriptionNotice.value = null
  return (data.text ?? '').trim()
}

/** POST audio blob to /api/voice/transcribe → { text, confidence }. */
async function _transcribeAudio(blob: Blob): Promise<string> {
  return _transcribeAudioWithLanguage(blob, 'speech.wav')
}

/** Start Silero VAD for hands-free speech detection (#1030). */
async function _startHandsFree(): Promise<void> {
  if (_sileroVad) return

  if (!micAccessAvailable.value) {
    errorMessage.value = _getMicContextError('handsFree')
    state.value = 'idle'
    return
  }

  state.value = 'listening'
  try {
    const { MicVAD } = await import('@ricky0123/vad-web')
    // Issue #1150: provide explicit asset paths so MicVAD can fetch its
    // ONNX model (silero_vad_legacy.onnx), worklet bundle, and WASM runtime
    // from the root of the frontend — these are copied to dist/ by the
    // vadAssetsPlugin in vite.config.ts.
    _sileroVad = await MicVAD.new({
      baseAssetPath: '/',
      onnxWASMBasePath: '/',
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
    _sileroVad.start()
    logger.debug('Silero VAD started (hands-free)')
  } catch (e) {
    logger.error('Silero VAD init failed:', e)
    // #1311: distinguish mic-denied from ONNX/WASM init failures
    const err = e instanceof Error ? e : new Error(String(e))
    if (err.name === 'NotAllowedError' || err.name === 'NotFoundError') {
      errorMessage.value = _getMicContextError('handsFree')
    } else if (
      typeof SharedArrayBuffer === 'undefined' ||
      err.message?.includes('SharedArrayBuffer')
    ) {
      errorMessage.value = _say('isolationRequired')
    } else {
      errorMessage.value = _sayFailed('handsFreeInitFailed', err.message)
    }
    state.value = 'idle'
  }
}

function _stopHandsFree(): void {
  if (_sileroVad) {
    try { _sileroVad.destroy() } catch { /* ignore */ }
    _sileroVad = null
  }
  audioLevel.value = 0
}

/** A turn that produced nothing to send: hands-free goes on listening, its VAD never stopped. */
function _awaitNextSpeech(): void {
  state.value = isActive.value && mode.value === 'hands-free' && _sileroVad ? 'listening' : 'idle'
}

/** Called by Silero VAD when speech ends: encode, transcribe, dispatch. */
function _handleVadSpeechEnd(audio: Float32Array): void {
  if (!isActive.value || state.value !== 'listening') return
  // Issue #1371: Ignore VAD events during TTS cooldown to prevent echo loop.
  // Silero VAD captures TTS speaker audio via mic; without this guard the
  // captured audio would be transcribed and sent back to the LLM.
  if (_ttsCooldownTimer) return
  state.value = 'processing'
  const wavBlob = float32ToWav(audio, 16000)
  _transcribeAudio(wavBlob)
    .then((text) => {
      if (!text || !isActive.value) {
        _awaitNextSpeech()
        return
      }
      _dispatchTranscript(text)
    })
    .catch((err) => {
      if (err instanceof DOMException && err.name === 'AbortError') { _awaitNextSpeech(); return }
      logger.error('Hands-free transcription error:', err)
      errorMessage.value = _say('transcriptionFailed')
      _awaitNextSpeech()
    })
}

/** Test-only: reset module-level state to its initial values. */
export function _resetForTests(): void {
  state.value = 'idle'
  mode.value = 'walkie-talkie'
  currentTranscript.value = ''
  bubbles.value = []
  isActive.value = false
  errorMessage.value = ''
  transcriptionNotice.value = null
  silenceThreshold.value = DEFAULT_SILENCE_THRESHOLD_MS
  audioLevel.value = 0
  currentLanguage.value = 'en'
  _recognition = null
  _voiceUnsubscribe = null
  _vadAudioCtx = null
  _vadNode = null
  _micStream = null
  _sileroVad = null
  _whisperFallback = false
  _fallbackRecorder = null
  _fallbackStream = null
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

// #1334: Update STT language when preference changes mid-conversation
watch(prefLanguage, (newLang) => {
  currentLanguage.value = newLang || 'en'
  if (_recognition && state.value === 'listening') {
    const bcp47 = _LANG_TO_BCP47[newLang] || newLang
    _recognition.lang = bcp47
  }
  logger.debug('Language preference changed:', newLang)
})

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
      _startListeningInternal()
    } else if (mode.value === 'hands-free') {
      await _startHandsFree()
    } else if (mode.value === 'realtime-webrtc') {
      await _realtimeVoice.connect()
    }
    logger.debug('Voice conversation activated, mode:', mode.value)
  }

  function deactivate(): void {
    _stopRecognition()
    _stopHandsFree()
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
    if (state.value !== 'idle') return
    unlockAudio()
    if (mode.value === 'hands-free') {
      _startHandsFree()
    } else {
      _startListeningInternal()
    }
  }

  function stopListening(): void {
    if (mode.value === 'hands-free') {
      _stopHandsFree()
      state.value = 'idle'
    } else if (_fallbackRecorder && _fallbackRecorder.state !== 'inactive') {
      _stopWhisperFallback()
    } else if (_recognition) {
      _recognition.stop()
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
      _stopHandsFree()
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
      _initVad().then(() => _startListeningInternal())
    } else if (wasActive && newMode === 'hands-free') {
      _startHandsFree()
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
    transcriptionNotice,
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
