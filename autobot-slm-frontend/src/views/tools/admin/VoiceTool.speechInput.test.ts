// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import VoiceTool from './VoiceTool.vue'
import { BROWSER_RECOGNITION_STORAGE_KEY } from '@/composables/useSlmSpeechInput'
import { backendClient } from '@/testing/mockAutobotBackendClient'
import en from '@/locales/en.json'

/**
 * AutoBot's own transcription is the default; the browser's recogniser, which may send the recording to the
 * browser maker, runs only after the person chose it (#24114).
 */

vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ token: 'test-token' }) }))
vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const messages = en.tools.admin.voiceSpeech

let recognitions: FakeRecognition[] = []

class FakeRecognition {
  continuous = false
  interimResults = false
  lang = ''
  onstart: (() => void) | null = null
  onresult: ((e: unknown) => void) | null = null
  onend: (() => void) | null = null
  onerror: ((e: { error: string }) => void) | null = null
  aborted = false
  constructor() {
    recognitions.push(this)
  }
  start(): void {
    this.onstart?.()
  }
  stop(): void {}
  abort(): void {
    this.aborted = true
  }
}

let recorders: FakeRecorder[] = []

class FakeRecorder {
  static isTypeSupported = (type: string): boolean => type.startsWith('audio/webm')
  state = 'inactive'
  mimeType = 'audio/webm;codecs=opus'
  ondataavailable: ((e: { data: Blob }) => void) | null = null
  onstop: (() => void) | null = null
  constructor() {
    recorders.push(this)
  }
  start(): void {
    this.state = 'recording'
  }
  stop(): void {
    this.state = 'inactive'
    this.ondataavailable?.({ data: new Blob(['audio'], { type: this.mimeType }) })
    this.onstop?.()
  }
}

let players: FakeAudio[] = []

class FakeAudio {
  playbackRate = 1
  onplay: (() => void) | null = null
  onended: (() => void) | null = null
  onerror: (() => void) | null = null
  constructor(public src: string) {
    players.push(this)
  }
  play = (): Promise<void> => Promise.resolve()
  pause(): void {}
}

const stopTrack = vi.fn()
const getUserMedia = vi.fn()
const stream = { getTracks: () => [{ stop: stopTrack }] }

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
}

/** What `POST /voice/transcribe` answers; `POST /voice/speak` always answers audio. */
function answerWith(status: number, body: unknown): void {
  backendClient.rawRequest.mockImplementation(async (path: string) =>
    path === '/voice/transcribe'
      ? json(status, body)
      : new Response(new Uint8Array([1]), { status: 200, headers: { 'content-type': 'audio/wav' } }),
  )
}

const mountTool = (): VueWrapper => mount(VoiceTool, { global: { plugins: [i18n] } })

const micButton = (wrapper: VueWrapper) => wrapper.get('button')

async function record(wrapper: VueWrapper): Promise<void> {
  await micButton(wrapper).trigger('click')
  await flushPromises()
  await micButton(wrapper).trigger('click')
  await flushPromises()
}

const chooseBrowser = (wrapper: VueWrapper) =>
  wrapper.get('[data-testid="browser-recognition"] input[type="checkbox"]').setValue(true)

const turnAutoListenOn = (wrapper: VueWrapper) =>
  wrapper.findAll('button').find((button) => button.classes().includes('h-6'))!.trigger('click')

beforeEach(() => {
  recognitions = []
  recorders = []
  players = []
  localStorage.removeItem(BROWSER_RECOGNITION_STORAGE_KEY)
  stopTrack.mockReset()
  getUserMedia.mockReset()
  getUserMedia.mockResolvedValue(stream)
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia } })
  vi.stubGlobal('SpeechRecognition', FakeRecognition)
  vi.stubGlobal('webkitSpeechRecognition', FakeRecognition)
  vi.stubGlobal('MediaRecorder', FakeRecorder)
  vi.stubGlobal('Audio', FakeAudio)
  URL.createObjectURL = vi.fn(() => 'blob:test')
  URL.revokeObjectURL = vi.fn()
  backendClient.rawRequest.mockReset()
  answerWith(200, { text: 'hello there' })
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  Reflect.deleteProperty(navigator, 'mediaDevices')
  localStorage.removeItem(BROWSER_RECOGNITION_STORAGE_KEY)
})

describe('VoiceTool recognises speech with AutoBot unless the browser was chosen', () => {
  it('records one utterance, sends it to AutoBot and never touches the browser recogniser', async () => {
    const wrapper = mountTool()
    await record(wrapper)

    expect(recognitions).toHaveLength(0)
    const [path, options] = backendClient.rawRequest.mock.calls[0]
    expect(path).toBe('/voice/transcribe')
    expect(options.method).toBe('POST')
    const form = options.body as FormData
    expect((form.get('audio') as File).name).toBe('speech.webm')
    expect(form.get('language')).toBe('en-US')
    expect(backendClient.rawRequest.mock.calls[1][0]).toBe('/voice/speak')
    expect(wrapper.text()).toContain('hello there')
    expect(stopTrack).toHaveBeenCalled()
  })

  it('does not fall back to the browser when AutoBot fails', async () => {
    answerWith(503, { detail: 'Speech recognition is not available right now' })
    const wrapper = mountTool()
    await record(wrapper)

    expect(recognitions).toHaveLength(0)
    expect(wrapper.text()).toContain(messages.notConfigured)
    expect(backendClient.rawRequest).toHaveBeenCalledTimes(1)
  })

  it('keeps the choice in this browser, says speech may leave AutoBot, and then uses the browser', async () => {
    const wrapper = mountTool()
    expect(wrapper.text()).toContain(messages.useBrowserWarning)
    await chooseBrowser(wrapper)
    expect(localStorage.getItem(BROWSER_RECOGNITION_STORAGE_KEY)).toBe('on')

    await micButton(wrapper).trigger('click')
    expect(recognitions).toHaveLength(1)
    expect(getUserMedia).not.toHaveBeenCalled()
  })
})

describe('VoiceTool says why there is no transcript', () => {
  it.each([
    [400, messages.badRecording],
    [403, messages.forbidden],
    [413, messages.tooLarge],
    [415, messages.unsupportedType],
    [429, messages.tooMany],
    [503, messages.notConfigured],
    [500, messages.transcribeFailedStatus.replace('{status}', '500')],
  ])('on %i', async (status, message) => {
    answerWith(status, { detail: 'server text' })
    const wrapper = mountTool()
    await record(wrapper)
    expect(wrapper.text()).toContain(message)
    expect(wrapper.text()).not.toContain('server text')
  })

  it('names the recording a long upload was left as', async () => {
    answerWith(202, { recording_id: 42, status: 'queued' })
    const wrapper = mountTool()
    await record(wrapper)
    expect(wrapper.text()).toContain(messages.queued.replace('{id}', '42'))
    expect(backendClient.rawRequest).toHaveBeenCalledTimes(1)
  })

  it('names the saved recording that could not be queued', async () => {
    answerWith(503, { detail: { code: 'queue_unavailable', recording_id: 7 } })
    const wrapper = mountTool()
    await record(wrapper)
    expect(wrapper.text()).toContain(messages.queueUnavailable.replace('{id}', '7'))
  })

  it('says when nothing was heard', async () => {
    answerWith(200, { text: '  ' })
    const wrapper = mountTool()
    await record(wrapper)
    expect(wrapper.text()).toContain(messages.nothingHeard)
  })

  it('says when AutoBot cannot be reached', async () => {
    backendClient.rawRequest.mockRejectedValue(new Error('offline'))
    const wrapper = mountTool()
    await record(wrapper)
    expect(wrapper.text()).toContain(messages.transcribeFailed)
  })

  it('says when the microphone is refused, without switching to the browser', async () => {
    getUserMedia.mockRejectedValue(Object.assign(new Error('denied'), { name: 'NotAllowedError' }))
    const wrapper = mountTool()
    await micButton(wrapper).trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(messages.micRefused)
    expect(recognitions).toHaveLength(0)
    expect(backendClient.rawRequest).not.toHaveBeenCalled()
  })

  it('says when this page cannot record', async () => {
    Reflect.deleteProperty(navigator, 'mediaDevices')
    const wrapper = mountTool()
    await micButton(wrapper).trigger('click')
    expect(wrapper.text()).toContain(messages.micUnavailable)
    expect(recognitions).toHaveLength(0)
  })
})

describe('VoiceTool keeps each recording to itself', () => {
  it('does not speak the last transcript again when the next browser recording fails before it starts', async () => {
    const wrapper = mountTool()
    await chooseBrowser(wrapper)
    await micButton(wrapper).trigger('click')
    const first = recognitions[0]
    first.onresult?.({ resultIndex: 0, results: { length: 1, 0: { isFinal: true, 0: { transcript: 'hi' } } } })
    first.onend?.()
    await flushPromises()
    players[0].onended?.()
    await flushPromises()
    expect(backendClient.rawRequest).toHaveBeenCalledTimes(1)

    vi.spyOn(FakeRecognition.prototype, 'start').mockImplementation(() => {})
    await micButton(wrapper).trigger('click')
    recognitions[1].onerror?.({ error: 'not-allowed' })
    recognitions[1].onend?.()
    await flushPromises()

    expect(backendClient.rawRequest).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain(messages.micRefused)
  })
})

describe('VoiceTool auto listen uses the chosen engine', () => {
  it('records again after the reply when AutoBot recognises', async () => {
    const wrapper = mountTool()
    await turnAutoListenOn(wrapper)
    await record(wrapper)
    players[0].onended?.()
    await flushPromises()

    expect(recorders).toHaveLength(2)
    expect(recognitions).toHaveLength(0)
  })

  it('starts the browser again after the reply when the browser was chosen', async () => {
    const wrapper = mountTool()
    await chooseBrowser(wrapper)
    await turnAutoListenOn(wrapper)
    await micButton(wrapper).trigger('click')
    const first = recognitions[0]
    first.onresult?.({ resultIndex: 0, results: { length: 1, 0: { isFinal: true, 0: { transcript: 'hi' } } } })
    first.onend?.()
    await flushPromises()
    players[0].onended?.()
    await flushPromises()

    expect(recognitions).toHaveLength(2)
    expect(getUserMedia).not.toHaveBeenCalled()
  })
})

describe('leaving VoiceTool', () => {
  it('releases the microphone, clears its timer and sends nothing', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const wrapper = mountTool()
    await micButton(wrapper).trigger('click')
    await vi.advanceTimersByTimeAsync(0)
    expect(vi.getTimerCount()).toBe(1)
    wrapper.unmount()

    expect(stopTrack).toHaveBeenCalled()
    expect(recorders[0].state).toBe('inactive')
    expect(vi.getTimerCount()).toBe(0)
    expect(backendClient.rawRequest).not.toHaveBeenCalled()
  })

  it('releases a microphone that opens only after the tool was left', async () => {
    let grant: (value: unknown) => void = () => {}
    getUserMedia.mockReturnValue(new Promise((resolve) => { grant = resolve }))
    const wrapper = mountTool()
    await micButton(wrapper).trigger('click')
    wrapper.unmount()
    grant(stream)
    await flushPromises()

    expect(stopTrack).toHaveBeenCalled()
    expect(recorders).toHaveLength(0)
  })

  it('aborts an upload under way', async () => {
    backendClient.rawRequest.mockReturnValue(new Promise<Response>(() => {}))
    const wrapper = mountTool()
    await record(wrapper)
    wrapper.unmount()
    expect((backendClient.rawRequest.mock.calls[0][1].signal as AbortSignal).aborted).toBe(true)
  })

  it('aborts the browser recogniser', async () => {
    const wrapper = mountTool()
    await chooseBrowser(wrapper)
    await micButton(wrapper).trigger('click')
    wrapper.unmount()
    expect(recognitions[0].aborted).toBe(true)
    expect(recognitions[0].onend).toBeNull()
  })
})
