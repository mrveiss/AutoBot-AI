// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * VoiceSettingsPanel, #23316: a voice is created only with the speaker's consent attested, the
 * attestation reaches `createVoice`, and a custom voice without a consent record says so.
 * #24385: adding, deleting and the consent mark are shown to an administrator only.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick, ref } from 'vue'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { browserSpeechChosen, conversationMode } from '@/composables/browserSpeech'
import SpeechRecognitionNotice from '@/components/speech/SpeechRecognitionNotice.vue'
import { useUserStore, type UserProfile } from '@/stores/useUserStore'
import type { VoiceProfile } from '@/composables/useVoiceProfiles'

const createVoice = vi.fn(async () => true)
const voices = ref<VoiceProfile[]>([])

vi.mock('@/composables/useVoiceProfiles', () => ({
  useVoiceProfiles: () => ({
    voices,
    selectedVoiceId: ref(''),
    personalityVoiceId: ref(null),
    personalityVoiceIds: ref({}),
    loading: ref(false),
    error: ref(null),
    errorKey: ref(null),
    fetchVoices: vi.fn(),
    selectVoice: vi.fn(),
    createVoice,
    deleteVoice: vi.fn(),
    fetchPersonalityVoice: vi.fn(),
  }),
}))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn() }) }))
vi.mock('@/composables/micCapture', () => ({
  micAudioProcessing: ref(true),
  openMicStream: vi.fn(),
  setMicAudioProcessing: vi.fn(),
}))

function signIn(role: string) {
  useUserStore().currentUser = { id: 'u1', username: 'u1', role } as UserProfile
}

beforeEach(() => {
  setActivePinia(createPinia())
  signIn('admin')
})

async function mountPanel() {
  const { default: VoiceSettingsPanel } = await import('../VoiceSettingsPanel.vue')
  const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
  return mount(VoiceSettingsPanel, {
    global: { plugins: [i18n], stubs: { Icon: true, VoiceBundleInfo: true, SpeechRecognitionNotice: true } },
  })
}

/** Open the add-voice dialog with a name and an audio file chosen, consent left as the test sets it. */
async function openFilledDialog() {
  const wrapper = await mountPanel()
  await wrapper.find('.add-voice-btn').trigger('click')
  await wrapper.find('.dialog input[type="text"]').setValue('Narrator')
  const file = new File([new Uint8Array([1])], 'sample.wav', { type: 'audio/wav' })
  const picker = wrapper.find('.dialog input[type="file"]')
  Object.defineProperty(picker.element, 'files', { value: [file] })
  await picker.trigger('change')
  return wrapper
}

const submit = (wrapper: Awaited<ReturnType<typeof mountPanel>>) => wrapper.find('.submit-btn')

describe('VoiceSettingsPanel consent (#23316)', () => {
  beforeEach(() => {
    createVoice.mockClear()
    voices.value = []
  })

  it('keeps Create disabled until consent is attested', async () => {
    const wrapper = await openFilledDialog()
    expect(submit(wrapper).attributes('disabled')).toBeDefined()
    await wrapper.find('fieldset input[type="text"]').setValue('   ')
    expect(submit(wrapper).attributes('disabled')).toBeDefined()
  })

  it('hands the chosen recording and the attestation to "try this voice" (#23397)', async () => {
    const wrapper = await openFilledDialog()
    await wrapper.find('fieldset input[type="checkbox"]').setValue(true)

    const tryOut = wrapper.findComponent({ name: 'VoiceCloneTryOut' })
    expect(tryOut.props()).toMatchObject({ filename: 'sample.wav', consent: { self: true } })
    expect(tryOut.props('audio')).toBeInstanceOf(File)
  })

  it('sends a self attestation when the voice is the creator\'s own', async () => {
    const wrapper = await openFilledDialog()
    await wrapper.find('fieldset input[type="checkbox"]').setValue(true)
    expect(wrapper.find('fieldset input[type="text"]').exists()).toBe(false)
    await submit(wrapper).trigger('click')
    await flushPromises()
    expect(createVoice).toHaveBeenCalledWith('Narrator', expect.any(File), 'sample.wav', { self: true })
  })

  it('sends the named speaker, trimmed, when the voice is someone else\'s', async () => {
    const wrapper = await openFilledDialog()
    await wrapper.find('fieldset input[type="text"]').setValue('  Ada Lovelace ')
    await submit(wrapper).trigger('click')
    await flushPromises()
    expect(createVoice).toHaveBeenCalledWith('Narrator', expect.any(File), 'sample.wav', {
      self: false,
      speaker: 'Ada Lovelace',
    })
  })

  it('marks only a custom voice that has no consent record', async () => {
    const consent = { self_clone: true, speaker: null, attested_by: 'u1', attested_at: '2026-12-19T00:00:00Z' }
    voices.value = [
      { id: 'old', name: 'Old clone', builtin: false, consent: null },
      { id: 'new', name: 'New clone', builtin: false, consent },
      { id: 'alba', name: 'Alba', builtin: true },
    ]
    const wrapper = await mountPanel()
    const marked = wrapper
      .findAll('.voice-item')
      .filter((item) => item.text().includes(en.voice.consent.notRecorded))
      .map((item) => item.find('.voice-name').text())
    expect(marked).toEqual(['Old clone'])
  })
})

describe('VoiceSettingsPanel for each kind of user (#24385)', () => {
  beforeEach(() => {
    voices.value = [{ id: 'old', name: 'Old clone', builtin: false, consent: null }]
  })

  it.each(['admin', 'superadmin'])('offers an %s to add and delete voices', async (role) => {
    signIn(role)
    const wrapper = await mountPanel()
    expect(wrapper.find('.add-voice-btn').exists()).toBe(true)
    expect(wrapper.find('.delete-btn').exists()).toBe(true)
  })

  it.each(['user', 'editor'])('offers an %s the voice to choose, and nothing to add or delete', async (role) => {
    signIn(role)
    const wrapper = await mountPanel()
    expect(wrapper.text()).toContain('Old clone')
    expect(wrapper.find('.add-voice-btn').exists()).toBe(false)
    expect(wrapper.find('.delete-btn').exists()).toBe(false)
    expect(wrapper.text()).not.toContain(en.voice.consent.notRecorded)
  })
})

describe('VoiceSettingsPanel speech engine (#20094)', () => {
  it('shows the browser\'s recogniser as off, says what it does, and takes the user\'s choice', async () => {
    const wrapper = await mountPanel()
    const box = wrapper.find<HTMLInputElement>('[data-testid="browser-speech"]')
    expect(box.element.checked).toBe(false)
    expect(wrapper.get(`#${box.attributes('aria-describedby')}`).text()).toBe(en.voice.browserSpeech.hint)

    await box.setValue(true)
    expect(browserSpeechChosen.value).toBe(true)
    await box.setValue(false)
    expect(browserSpeechChosen.value).toBe(false)
  })
})

describe('VoiceSettingsPanel: realtime mode (#24187)', () => {
  it('follows a change of mode while it is open', async () => {
    conversationMode.value = 'walkie-talkie'
    const wrapper = await mountPanel()
    const shown = () => wrapper.findComponent(SpeechRecognitionNotice).exists()
    expect(shown()).toBe(true)

    conversationMode.value = 'realtime-webrtc'
    await nextTick()
    expect(shown()).toBe(false)

    conversationMode.value = 'walkie-talkie'
    await nextTick()
    expect(shown()).toBe(true)
  })
})
