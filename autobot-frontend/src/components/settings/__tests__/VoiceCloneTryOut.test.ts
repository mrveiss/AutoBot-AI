// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** "Try this voice" calls the one-off clone route with the recording and the consent attestation (#23397). */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import VoiceCloneTryOut from '../VoiceCloneTryOut.vue'
import type { ConsentAttestation } from '@/composables/useVoiceProfiles'

const callRaw = vi.hoisted(() => vi.fn())
const textRefused = vi.hoisted(() => vi.fn())
vi.mock('@/composables/voiceTextLimit', () => ({ textRefused }))
vi.mock('@/composables/voiceSocketSentences', () => ({ TEXT_TOO_LONG_CODE: 'voice.text_too_long' }))
vi.mock('@/utils/ApiClient', () => ({ default: { callRaw } }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: () => 120000 } }))
vi.mock('@/composables/useVoiceProfiles', () => ({ VOICE_CONSENT_REQUIRED_CODE: 'voice.consent_required' }))

const started = vi.fn()
class AudioContextFake {
  destination = {}
  close = vi.fn(async () => undefined)
  decodeAudioData = vi.fn(async () => ({}))
  createBufferSource = () => ({ buffer: null, connect: vi.fn(), start: started })
}

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const AUDIO = new File([new Uint8Array([1])], 'sample.wav', { type: 'audio/wav' })

function mountIt(consent: ConsentAttestation | null) {
  return mount(VoiceCloneTryOut, {
    props: { audio: AUDIO, filename: 'sample.wav', consent },
    global: { plugins: [i18n] },
  })
}

async function ask(consent: ConsentAttestation) {
  const wrapper = mountIt(consent)
  await wrapper.get('[data-testid="try-voice-text"]').setValue(' Hello there ')
  await wrapper.get('[data-testid="try-voice"]').trigger('click')
  await flushPromises()
  return wrapper
}

describe('VoiceCloneTryOut (#23397)', () => {
  beforeEach(() => {
    callRaw.mockReset().mockResolvedValue(new Response(new Uint8Array([82]), { status: 200 }))
    started.mockClear()
    vi.stubGlobal('AudioContext', AudioContextFake)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('posts the text, the recording and the attestation to the route, and plays the answer', async () => {
    await ask({ self: false, speaker: 'Ada Lovelace' })

    const [method, path, init] = callRaw.mock.calls[0] as [string, string, { body: FormData }]
    expect([method, path]).toEqual(['post', '/api/voice/clone-voice'])
    expect(init.body.get('text')).toBe('Hello there')
    expect((init.body.get('reference_audio') as File).name).toBe('sample.wav')
    expect(init.body.get('consent_self')).toBe('false')
    expect(init.body.get('consent_speaker')).toBe('Ada Lovelace')
    await vi.waitFor(() => expect(started).toHaveBeenCalledOnce())
  })

  it('plays nothing for a recording that is no longer the chosen one', async () => {
    let answer: (response: Response) => void = () => undefined
    callRaw.mockReturnValue(new Promise<Response>((resolve) => (answer = resolve)))
    const wrapper = await ask({ self: true })

    await wrapper.setProps({ audio: new File([new Uint8Array([2])], 'other.wav'), filename: 'other.wav' })
    answer(new Response(new Uint8Array([82]), { status: 200 }))
    await flushPromises()

    expect(started).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="try-voice"]').attributes('disabled')).toBeUndefined()
  })

  it('cannot be asked without an attestation', async () => {
    const wrapper = mountIt(null)
    await wrapper.get('[data-testid="try-voice-text"]').setValue('Hello')

    expect(wrapper.get('[data-testid="try-voice"]').attributes('disabled')).toBeDefined()
    expect(callRaw).not.toHaveBeenCalled()
  })

  it('words a refusal itself and plays nothing', async () => {
    callRaw.mockResolvedValue(new Response('{"detail":{"code":"voice.consent_required"}}', { status: 400 }))
    const wrapper = await ask({ self: true })

    await vi.waitFor(() => expect(wrapper.get('[role="alert"]').text()).toBe(en.voice.errors.consentRequired))
    expect(started).not.toHaveBeenCalled()
  })

  it.each([
    ['voice.speech_not_configured', 503, en.voice.speechNotConfigured],
    ['voice.provider_cannot', 422, en.voice.errors.providerCannot],
  ])('words the refusal %s of the speech provider choice (#23066)', async (code, status, said) => {
    callRaw.mockResolvedValue(new Response(`{"detail":{"code":"${code}"}}`, { status }))
    const wrapper = await ask({ self: true })

    await vi.waitFor(() => expect(wrapper.get('[role="alert"]').text()).toBe(said))
    expect(started).not.toHaveBeenCalled()
  })

  it('says a text over the limit with the shared notice, not as a failed try (#24405)', async () => {
    callRaw.mockResolvedValue(new Response('{"detail":{"code":"voice.text_too_long"}}', { status: 413 }))
    const wrapper = await ask({ self: true })

    await vi.waitFor(() => expect(textRefused).toHaveBeenCalledOnce())
    await vi.waitFor(() => expect(wrapper.get('[data-testid="try-voice"]').attributes('disabled')).toBeUndefined())
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(started).not.toHaveBeenCalled()
  })
})
