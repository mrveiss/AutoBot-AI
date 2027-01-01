// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// What was asked of the voice socket since the last stop and has not ended, what an error frame means for it
// (#13299), and the socket audio still on its way to the timeline. Each sentence is known by the id sent with it,
// which the server echoes: the same text can be asked for twice.

import { effectScope, watch, type EffectScope } from 'vue'
import {
  notifyLanguageNotSpoken,
  notifySpeechNotConfigured,
  notifySpeechUnavailable,
  notifyVoiceNotOffered,
} from '@/composables/voiceOutputNotices'
import { usePreferences } from '@/composables/usePreferences'
import { signInNow } from '@/composables/voiceSignIn'
import { useVoiceProfiles } from '@/composables/useVoiceProfiles'
import { SPEECH_NOT_CONFIGURED_CODE } from '@/composables/voiceSpeechSetup'
import { textRefused } from '@/composables/voiceTextLimit'

/** The backend's code for a sentence that could not be synthesised. */
export const SPEECH_UNAVAILABLE_CODE = 'voice.speech_unavailable'
/** The backend's code for a named voice this person is not offered (#24385). */
export const VOICE_NOT_OFFERED_CODE = 'voice.not_offered'

/** The backend's code for a text longer than one request may speak (#24405). */
export const TEXT_TOO_LONG_CODE = 'voice.text_too_long'
/** The backend's code for a voice turn in a language that cannot be spoken (#20113). */
export const LANGUAGE_NOT_SPOKEN_CODE = 'voice.language_not_supported'

/** The codes of error frames answered here or by the queue: no "server error" is shown beside them (#13299). */
export function isSentenceRefusal(code: unknown): boolean {
  return [
    SPEECH_UNAVAILABLE_CODE,
    SPEECH_NOT_CONFIGURED_CODE,
    TEXT_TOO_LONG_CODE,
    VOICE_NOT_OFFERED_CODE,
    LANGUAGE_NOT_SPOKEN_CODE,
    'sentence_queue_full',
  ].includes(code as string)
}

/** Stop asking for a refused voice: the chosen one is let go, and the personality's is read again. */
export function dropRefusedVoice(voiceId: string): void {
  const { selectedVoiceId, selectVoice, fetchPersonalityVoice } = useVoiceProfiles()
  if (selectedVoiceId.value === voiceId) selectVoice('')
  void fetchPersonalityVoice()
  notifyVoiceNotOffered()
}

/** A sentence as it was asked for: saying it again uses the same voice and language. */
export interface Sentence {
  text: string
  voiceId: string
  language: string
  /** Of a voice turn's reply (#20113): the server then refuses a language it cannot speak. */
  turnLanguage?: string
}

/** *text* in the voice and language chosen now, whichever way it is then said; a voice turn brings its own. */
export function asChosen(text: string, turnLanguage = ''): Sentence {
  const { effectiveVoiceId } = useVoiceProfiles()
  const { language } = usePreferences()
  const chosen = { text, voiceId: effectiveVoiceId.value || '', language: turnLanguage || language.value || '' }
  return turnLanguage ? { ...chosen, turnLanguage } : chosen
}

let _signInWatch: EffectScope | null = null

/** A connection belongs to one sign-in: *ended* runs once, as soon as the present one ends or gives way to another. */
export function onSignInEnd(ended: () => void): void {
  _signInWatch?.stop()
  const scope = effectScope(true) // not the component's whose sentence happened to connect
  _signInWatch = scope
  scope.run(() => watch(signInNow, () => {
    scope.stop()
    ended()
  }, { flush: 'sync' }))
}

/** `reply` marks a "speak": the server streams it beside its sentence queue. */
let _awaited: (Sentence & { id: string; reply: boolean; started?: boolean })[] = []
let _sent = 0
let _audioScheduled: Promise<void> = Promise.resolve()
let _lastDecoded: Promise<unknown> = Promise.resolve()

const _at = (id: unknown): number => _awaited.findIndex((sentence) => sentence.id === id)

export function nextSentenceId(): string {
  return `s${++_sent}`
}

export function sentenceSent(id: string, sentence: Sentence, reply = false): void {
  _awaited.push({ ...sentence, text: sentence.text.trim(), id, reply })
}

/** A start retires only earlier ones of its own kind: a "speak" replaces a "speak", the queue runs in turn. */
export function sentenceStarted(id: unknown): void {
  const at = _at(id)
  if (at < 0) return
  _awaited[at].started = true
  const { reply } = _awaited[at]
  _awaited = _awaited.filter((sentence, i) => i >= at || sentence.reply !== reply)
}

/**
 * An end without an id (an older server) settles the oldest one: answers come in the order asked.
 * False for a sentence that never started: its end must not close the audio of the one that did.
 */
export function sentenceEnded(id: unknown): boolean {
  const at = id === undefined ? 0 : _at(id)
  const ended = at >= 0 ? _awaited.splice(at, 1)[0] : undefined
  return id === undefined || ended?.started === true
}

/** Whether a frame carrying *id* is still waited for. Without an id (an older server) it cannot be told: take it. */
export function wantsAudio(id: unknown): boolean {
  return id === undefined || _at(id) >= 0
}

/** *decoding*, resolved no sooner than every one handed in before it has settled. */
export function inArrivalOrder<T>(decoding: Promise<T>): Promise<T> {
  const turn = Promise.allSettled([_lastDecoded, decoding]).then(() => decoding)
  _lastDecoded = turn
  return turn
}

/** A stop, a new reply or speech switched off: nothing sent before is waited for. */
export function forgetSentences(): void {
  _awaited = []
}

/** The socket closed: nothing is said again, as what was heard cannot be known, but a loss is said. */
export function socketClosed(): void {
  if (_awaited.length > 0) notifySpeechUnavailable()
  forgetSentences()
}

export function sentencesAwaited(): boolean {
  return _awaited.length > 0
}

/** A chunk from the socket that is being decoded; it never rejects. */
export function socketAudio(chunk: Promise<unknown>): void {
  _audioScheduled = Promise.all([_audioScheduled, chunk]).then(() => undefined)
}

/** After a stop: chunks still decoding are dropped, and one blocked by the browser may never finish. */
export function forgetSocketAudio(): void {
  _audioScheduled = Promise.resolve()
  _lastDecoded = Promise.resolve()
}

/** Resolves once every socket chunk received so far is on the timeline or dropped, or *signal* aborts. */
export function socketAudioScheduled(signal: AbortSignal): Promise<void> {
  const aborted = new Promise<void>((resolve) => signal.addEventListener('abort', () => resolve(), { once: true }))
  return Promise.race([_audioScheduled, aborted])
}

/**
 * One not heard at all, refused ones included, is said again; one that broke off is reported; one from before the
 * last stop is neither.
 *
 * One said again is heard after the sentences still awaited here, so it can follow a later one (#24543). That is
 * kept: taking the later ones back needs a frame that drops them from the server's queue alone ("barge_in" also
 * cuts the one being spoken), and one may have started before the frame arrives. It takes a voice that changes
 * between two sentences, a full sentence queue or a failed synthesis.
 */
export function handleSentenceError(
  msg: { code?: unknown; sentence_id?: unknown; audio_sent?: unknown },
  sayAgain: (sentence: Sentence) => void,
): void {
  if (msg.sentence_id === undefined && msg.code === 'sentence_queue_full') {
    // An older server's refusal: of the newest queued one (a "speak" is never queued), and no end follows it.
    const newest = _awaited.map((sentence) => sentence.reply).lastIndexOf(false)
    if (newest >= 0) sayAgain(_awaited.splice(newest, 1)[0]) // none of it was heard
    return
  }
  const at = _at(msg.sentence_id)
  if (at < 0) return
  // A "speak" that a newer one replaces: neither said again nor reported, also before the newer one starts.
  const replaced = _awaited[at].reply && _awaited.slice(at + 1).some((later) => later.reply)
  if (msg.code === VOICE_NOT_OFFERED_CODE) {
    // Not spoken, and no end follows: said once more without naming a voice, which is not refused.
    const [refused] = _awaited.splice(at, 1)
    dropRefusedVoice(refused.voiceId)
    if (!replaced) sayAgain({ ...refused, voiceId: '' })
    return
  }
  if (replaced) return
  if (msg.code === TEXT_TOO_LONG_CODE) {
    _awaited.splice(at, 1) // refused, and it would be refused again: not waited for and not said again
    textRefused()
    return
  }
  if (msg.code === SPEECH_NOT_CONFIGURED_CODE) {
    _awaited.splice(at, 1) // not waited for and not said again: it would be refused again (#23066)
    notifySpeechNotConfigured()
    return
  }
  if (msg.code === LANGUAGE_NOT_SPOKEN_CODE) {
    const [unspoken] = _awaited.splice(at, 1) // not waited for and not said again: its text is on screen
    notifyLanguageNotSpoken(unspoken.language)
    return
  }
  if (msg.code === 'sentence_queue_full') {
    sayAgain(_awaited.splice(at, 1)[0]) // refused: nothing will end it, and none of it was heard
    return
  }
  if (msg.audio_sent === false) sayAgain(_awaited[at])
  else notifySpeechUnavailable()
}
