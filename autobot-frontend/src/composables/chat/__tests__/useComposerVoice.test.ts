// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Behaviour parity for one-message dictation, moved out of ChatInput.vue (#18243): the transcript replaces
 * the draft, and a denied microphone is toasted. AutoBot's own recognition is the default; the browser's runs
 * only when the user has chosen it (#20094).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { effectScope, ref } from 'vue'

const showToast = vi.hoisted(() => vi.fn())
vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (k: string) => k }),
}))
vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  useToast: () => ({ showToast }),
}))

vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: { value: 'lv' } }) }))
vi.mock('@/utils/ApiClient', () => ({
  default: { callRaw: vi.fn(), call: vi.fn() },
}))
vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: () => 1000 } }))

import apiClient from '@/utils/ApiClient'
import { browserSpeechAllowed, browserSpeechChosen, setBrowserSpeechChosen } from '@/composables/browserSpeech'
import { FakeRecorder, installMicrophone, removeMicrophone } from '@/composables/__tests__/microphoneFake'
import { useComposerVoice } from '../useComposerVoice'

class FakeRecognition {
  static last: FakeRecognition | null = null
  continuous = true
  interimResults = false
  lang = ''
  onstart: (() => void) | null = null
  onresult: ((e: { results: unknown }) => void) | null = null
  onend: (() => void) | null = null
  onerror: ((e: { error: string }) => void) | null = null
  start = vi.fn(() => this.onstart?.())
  stop = vi.fn()
  abort = vi.fn()
  constructor() { FakeRecognition.last = this }
}

const win = window as unknown as Record<string, unknown>

beforeEach(() => {
  showToast.mockReset()
  FakeRecognition.last = null
  win.SpeechRecognition = FakeRecognition
  browserSpeechAllowed.value = true
  vi.mocked(apiClient.call).mockResolvedValue({ browser_recogniser_allowed: true } as never)
})
afterEach(() => {
  setBrowserSpeechChosen(false) // also forgets an earlier 'no network'
  delete win.SpeechRecognition
  delete win.webkitSpeechRecognition
})

describe('useComposerVoice with the browser\'s recogniser, chosen by the user', () => {
  beforeEach(() => { browserSpeechChosen.value = true })

  it('records one message: not continuous, interim results, and starts recording on start', () => {
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    const rec = FakeRecognition.last!
    expect(rec.continuous).toBe(false)
    expect(rec.interimResults).toBe(true)
    expect(rec.lang).toBe('lv-LV')
    expect(isVoiceRecording.value).toBe(true)
  })

  it('writes the joined transcript over the draft', () => {
    const text = ref('old')
    useComposerVoice(text).toggleVoiceInput()
    FakeRecognition.last!.onresult!({ results: [[{ transcript: 'hello ' }], [{ transcript: 'world' }]] })
    expect(text.value).toBe('hello world')
  })

  it('stops on a second toggle', () => {
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    toggleVoiceInput()
    expect(FakeRecognition.last!.stop).toHaveBeenCalledTimes(1)
    expect(isVoiceRecording.value).toBe(true) // sending stays blocked until the recogniser ends
    FakeRecognition.last!.onend!()
    expect(isVoiceRecording.value).toBe(false)
  })

  it('still takes the final transcript that arrives after Stop, before onend', () => {
    const text = ref('')
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(text)
    toggleVoiceInput()
    toggleVoiceInput()
    FakeRecognition.last!.onresult!({ results: [[{ transcript: 'final words' }]] })
    expect(text.value).toBe('final words')
    expect(isVoiceRecording.value).toBe(true)
  })

  it('a second press after Stop, when onend never comes, aborts the recogniser and frees the composer', () => {
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    toggleVoiceInput() // stop
    expect(isVoiceRecording.value).toBe(true)
    toggleVoiceInput() // the recogniser never ended
    expect(FakeRecognition.last!.abort).toHaveBeenCalledTimes(1)
    expect(isVoiceRecording.value).toBe(false)
    toggleVoiceInput() // and the next press records again
    expect(isVoiceRecording.value).toBe(true)
  })

  it('clears the recording state when recognition ends', () => {
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    FakeRecognition.last!.onend!()
    expect(isVoiceRecording.value).toBe(false)
  })

  it('toasts a denied microphone and stops recording', () => {
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    FakeRecognition.last!.onerror!({ error: 'not-allowed' })
    expect(isVoiceRecording.value).toBe(false)
    expect(showToast).toHaveBeenCalledWith('chat.input.micDenied', 'error')
  })

  it('does not toast other recognition errors', () => {
    const { toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    FakeRecognition.last!.onerror!({ error: 'no-speech' })
    expect(showToast).not.toHaveBeenCalled()
  })

  it('a toggle before onstart stops the pending recogniser instead of starting a second', () => {
    win.SpeechRecognition = class extends FakeRecognition { start = vi.fn() } // never reaches onstart
    const { toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    const first = FakeRecognition.last!
    toggleVoiceInput()
    expect(FakeRecognition.last).toBe(first)
    expect(first.stop).toHaveBeenCalledTimes(1)
  })

  it('a start() that throws leaves no dead recogniser: it toasts and the next toggle starts again', () => {
    win.SpeechRecognition = class extends FakeRecognition {
      start = vi.fn(() => { throw new Error('InvalidStateError') })
    }
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    const failed = FakeRecognition.last!
    expect(isVoiceRecording.value).toBe(false)
    expect(showToast).toHaveBeenCalledWith('chat.input.micDenied', 'error')
    toggleVoiceInput()
    expect(failed.stop).not.toHaveBeenCalled() // it started a new one rather than stopping the dead one
    expect(FakeRecognition.last).not.toBe(failed)
  })

  it('ignores callbacks of an older recogniser', () => {
    const text = ref('')
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(text)
    toggleVoiceInput()
    const old = FakeRecognition.last!
    old.onend!()
    toggleVoiceInput()
    expect(FakeRecognition.last).not.toBe(old)
    old.onend!()
    old.onresult!({ results: [[{ transcript: 'stale' }]] })
    expect(isVoiceRecording.value).toBe(true)
    expect(text.value).toBe('')
  })

  it('aborts capture and drops late results when the composer scope ends', () => {
    const scope = effectScope()
    const text = ref('')
    scope.run(() => useComposerVoice(text).toggleVoiceInput())
    const rec = FakeRecognition.last!
    scope.stop()
    expect(rec.abort).toHaveBeenCalledTimes(1)
    rec.onresult!({ results: [[{ transcript: 'late' }]] })
    expect(text.value).toBe('')
  })
})

describe('useComposerVoice with AutoBot\'s own recognition (#20094)', () => {
  const answer = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })
  const recording = () => vi.waitFor(() => expect(FakeRecorder.last?.state).toBe('recording'))

  beforeEach(() => {
    vi.mocked(apiClient.callRaw).mockReset()
    installMicrophone()
  })
  afterEach(removeMicrophone)

  it.each([
    ['not chosen', false, true],
    ['chosen but absent from the browser', true, false],
  ])('records for AutoBot when the browser\'s recogniser is %s', async (_name, chosen, present) => {
    browserSpeechChosen.value = chosen
    if (!present) delete win.SpeechRecognition
    vi.mocked(apiClient.callRaw).mockResolvedValue(answer(200, { text: ' labdien ' }))
    const text = ref('old')
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(text)
    toggleVoiceInput()
    await recording()
    expect(isVoiceRecording.value).toBe(true)
    toggleVoiceInput()
    expect(isVoiceRecording.value).toBe(true) // sending stays blocked until the words are there
    await vi.waitFor(() => expect(text.value).toBe('labdien'))
    expect(isVoiceRecording.value).toBe(false)
    expect(FakeRecognition.last).toBeNull()
    const [, path, init] = vi.mocked(apiClient.callRaw).mock.calls[0] as unknown as [string, string, { body: FormData }]
    expect(path).toBe('/api/voice/transcribe')
    expect(init.body.get('language')).toBe('lv')
  })

  it('says why there is no text, in the user\'s language, and keeps the draft', async () => {
    vi.mocked(apiClient.callRaw).mockResolvedValue(answer(503, { detail: 'Traceback: boom' }))
    const text = ref('draft')
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(text)
    toggleVoiceInput()
    await recording()
    toggleVoiceInput()
    await vi.waitFor(() => expect(showToast).toHaveBeenCalledWith('transcriber.queued.failed', 'error'))
    expect(text.value).toBe('draft')
    expect(isVoiceRecording.value).toBe(false)
  })

  it('says where a recording is that the server finishes in the background', async () => {
    vi.mocked(apiClient.callRaw).mockResolvedValue(answer(202, { status: 'queued', recording_id: 41 }))
    const { toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    await recording()
    toggleVoiceInput()
    await vi.waitFor(() =>
      expect(showToast).toHaveBeenCalledWith('transcriber.queued.background chat.input.recordingKept', 'info'))
  })

  it('goes over to AutoBot\'s own when the browser\'s recogniser has no network', async () => {
    browserSpeechChosen.value = true
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    const browser = FakeRecognition.last!
    browser.onerror!({ error: 'network' })
    browser.onend!()
    await recording()
    expect(isVoiceRecording.value).toBe(true)
    expect(FakeRecognition.last).toBe(browser)
  })

  it('does not open the microphone again when the network is missed only after Stop', () => {
    browserSpeechChosen.value = true
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    toggleVoiceInput()
    FakeRecognition.last!.onerror!({ error: 'network' })
    expect(isVoiceRecording.value).toBe(false)
    expect(FakeRecorder.last).toBeNull()
    expect(showToast).toHaveBeenCalledWith('chat.voice.session.transcriptionFailed', 'error')
  })

  it('stops the browser\'s recogniser even if the choice comes back at once', () => {
    browserSpeechChosen.value = true
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    browserSpeechChosen.value = false
    browserSpeechChosen.value = true
    expect(FakeRecognition.last!.abort).toHaveBeenCalledTimes(1)
    expect(isVoiceRecording.value).toBe(false)
  })

  it('stops the browser\'s recogniser when the choice is withdrawn', async () => {
    browserSpeechChosen.value = true
    const { isVoiceRecording, toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    browserSpeechChosen.value = false
    await vi.waitFor(() => expect(FakeRecognition.last!.abort).toHaveBeenCalled())
    expect(isVoiceRecording.value).toBe(false)
  })

  it('says so when a press gives up words that are still being worked out', async () => {
    vi.mocked(apiClient.callRaw).mockImplementation(() => new Promise(() => undefined))
    const { isTranscribing, isVoiceRecording, toggleVoiceInput } = useComposerVoice(ref(''))
    toggleVoiceInput()
    await recording()
    toggleVoiceInput()
    expect(isTranscribing.value).toBe(true)
    toggleVoiceInput()
    expect(showToast).toHaveBeenCalledWith('chat.input.dictationCancelled', 'info')
    expect(isVoiceRecording.value).toBe(false)
    expect(isTranscribing.value).toBe(false)
  })

  it('toasts a denied microphone', async () => {
    installMicrophone(Object.assign(new Error('denied'), { name: 'NotAllowedError' }))
    useComposerVoice(ref('')).toggleVoiceInput()
    await vi.waitFor(() => expect(showToast).toHaveBeenCalledWith('chat.input.micDenied', 'error'))
  })

  it('says the page cannot open the microphone rather than using the browser\'s recogniser', () => {
    removeMicrophone()
    useComposerVoice(ref('')).toggleVoiceInput()
    expect(showToast).toHaveBeenCalledWith('chat.voice.micUnavailable', 'warning')
    expect(FakeRecognition.last).toBeNull()
  })

  it('closes the microphone and sends nothing when the composer goes away', async () => {
    const tracks = installMicrophone()
    const scope = effectScope()
    scope.run(() => useComposerVoice(ref('')).toggleVoiceInput())
    await recording()
    scope.stop()
    expect(tracks.stop).toHaveBeenCalled()
    expect(apiClient.callRaw).not.toHaveBeenCalled()
  })
})
