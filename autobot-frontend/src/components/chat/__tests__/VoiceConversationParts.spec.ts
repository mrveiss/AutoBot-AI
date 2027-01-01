// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #22349: the presentational parts the voice panel and the voice overlay share -- state ring, mic button, notices,
// hands-free controls and the mode controls.
import { describe, it, expect, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { BaseSelectMenu } from '@autobot/ui'
vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (k: string) => k, locale: { value: 'en' } }),
}))

const providers = vi.hoisted(() => ({ body: { selected: '', providers: [] as unknown[] }, down: false }))
vi.mock('@/utils/ApiClient', () => ({ default: {
  call: async () => {
    if (providers.down) throw new Error('offline')
    return providers.body
  },
} }))

import { browserSpeechChosen, conversationMode } from '@/composables/browserSpeech'
import SpeechRecognitionNotice from '@/components/speech/SpeechRecognitionNotice.vue'
import VoiceStateRing from '../VoiceStateRing.vue'
import VoiceMicButton from '../VoiceMicButton.vue'
import VoiceConversationNotices from '../VoiceConversationNotices.vue'
import VoiceHandsFreeControls from '../VoiceHandsFreeControls.vue'
import VoiceModeControls from '../VoiceModeControls.vue'

const global = {
  mocks: { $t: (k: string, p?: unknown) => (p ? `${k}|${JSON.stringify(p)}` : k) },
  stubs: { Icon: true }
}

describe('VoiceStateRing (#22349)', () => {
  it.each(['idle', 'listening', 'processing', 'speaking'] as const)(
    'carries the %s state class on the ring and the label',
    (state) => {
      const wrapper = mount(VoiceStateRing, { props: { state, icon: 'microphone', label: 'L' }, global })
      expect(wrapper.get('[data-testid="voice-state-ring"]').classes()).toContain(`voice-state__ring--${state}`)
      expect(wrapper.get('[data-testid="voice-state-label"]').classes()).toContain(`voice-state__label--${state}`)
      expect(wrapper.get('[data-testid="voice-state-label"]').text()).toBe('L')
    }
  )
})

describe('VoiceMicButton (#22349)', () => {
  const mountMic = (state: 'idle' | 'listening' | 'processing' | 'speaking') =>
    mount(VoiceMicButton, { props: { state, icon: 'microphone', label: 'Listening', hint: 'Tap to stop' }, global })

  it('names the button with the label, shows the hint and emits click', async () => {
    const wrapper = mountMic('idle')
    const button = wrapper.get('[data-testid="voice-mic"]')
    expect(button.attributes('aria-label')).toBe('Listening')
    expect(wrapper.get('[data-testid="voice-hint"]').text()).toBe('Tap to stop')
    await button.trigger('click')
    expect(wrapper.emitted('click')).toHaveLength(1)
  })

  it('is disabled only while processing', () => {
    expect(mountMic('processing').get('[data-testid="voice-mic"]').attributes('disabled')).toBeDefined()
    expect(mountMic('speaking').get('[data-testid="voice-mic"]').attributes('disabled')).toBeUndefined()
  })

  it('shows the two pulse rings only while listening', () => {
    expect(mountMic('listening').findAll('[data-testid="voice-pulse"]')).toHaveLength(2)
    expect(mountMic('idle').findAll('[data-testid="voice-pulse"]')).toHaveLength(0)
  })
})

describe('VoiceConversationNotices (#22349)', () => {
  it('renders the error as an alert, and nothing else when the context is secure', () => {
    const props = { error: 'boom', showInsecureContext: false, origin: 'o' }
    const wrapper = mount(VoiceConversationNotices, { props, global })
    expect(wrapper.get('[data-testid="voice-error"]').attributes('role')).toBe('alert')
    expect(wrapper.find('[data-testid="voice-cert-warning"]').exists()).toBe(false)
  })

  it('renders the mic-blocked warning with the origin in the second step', () => {
    const props = { error: null, showInsecureContext: true, origin: 'https://host' }
    const wrapper = mount(VoiceConversationNotices, { props, global })
    expect(wrapper.find('[data-testid="voice-error"]').exists()).toBe(false)
    const warning = wrapper.get('[data-testid="voice-cert-warning"]')
    expect(warning.attributes('role')).toBe('status')
    expect(warning.text()).toContain('chat.voice.micBlocked')
    expect(warning.text()).toContain('https://host')
  })

  it('names walkie-talkie as a way out only when the browser\'s own recogniser is chosen (#20094)', async () => {
    const props = { error: null, showInsecureContext: true, origin: 'o' }
    const wrapper = mount(VoiceConversationNotices, { props, global })
    expect(wrapper.text()).not.toContain('chat.voice.walkieTalkieFallback')
    vi.stubGlobal('SpeechRecognition', class {})
    browserSpeechChosen.value = true
    await nextTick()
    expect(wrapper.text()).toContain('chat.voice.walkieTalkieFallback')
    browserSpeechChosen.value = false
    vi.unstubAllGlobals()
  })
})

describe('VoiceConversationNotices: background transcription (#23731)', () => {
  const RouterLink = { name: 'RouterLink', props: ['to'], template: '<a><slot /></a>' }
  const mountNotice = (notice: { tone: 'info' | 'error'; messageKey: string; recordingId: number | null }) =>
    mount(VoiceConversationNotices, {
      props: { error: null, showInsecureContext: false, origin: 'o', notices: [notice] },
      global: { ...global, components: { RouterLink } },
    })

  it('links to the queued recording and reports the follow and the dismissal', async () => {
    const wrapper = mountNotice({ tone: 'info', messageKey: 'transcriber.queued.background', recordingId: 41 })
    expect(wrapper.text()).toContain('transcriber.queued.background')
    const link = wrapper.findComponent(RouterLink)
    expect(link.props('to')).toEqual({ name: 'transcriber-recording', params: { recordingId: '41' } })
    await wrapper.get('[data-testid="voice-recording-link"]').trigger('click')
    expect(wrapper.emitted('open-recording')).toHaveLength(1)
    await wrapper.get('[data-testid="voice-transcription"] button').trigger('click')
    expect(wrapper.emitted('dismiss-notice')).toHaveLength(1)
  })

  it('shows a refusal without a link when no recording was saved', () => {
    const wrapper = mountNotice({ tone: 'error', messageKey: 'transcriber.queued.noSpace', recordingId: null })
    expect(wrapper.get('[data-testid="voice-transcription"]').attributes('role')).toBe('alert')
    expect(wrapper.find('[data-testid="voice-recording-link"]').exists()).toBe(false)
  })
})

describe('VoiceHandsFreeControls (#22349)', () => {
  const mountControls = (silenceMs = 1500) =>
    mount(VoiceHandsFreeControls, { props: { level: 0.5, silenceMs, label: 'Silence' }, global })

  it('names the level bar and shows the level', () => {
    const bar = mountControls().get('[role="progressbar"]')
    expect(bar.attributes('aria-label')).toBe('chat.voice.inputLevel')
    expect(bar.attributes('aria-valuenow')).toBe('50')
  })

  it('labels the slider and shows its value in seconds', () => {
    const wrapper = mountControls(1500)
    const slider = wrapper.get('[data-testid="voice-silence"]')
    expect(wrapper.get('label').attributes('for')).toBe(slider.attributes('id'))
    expect(wrapper.get('[data-testid="voice-silence-value"]').text()).toContain('"seconds":"1.5"')
  })

  it('emits the slider value as a number', async () => {
    const wrapper = mountControls()
    const slider = wrapper.get('[data-testid="voice-silence"]')
    ;(slider.element as HTMLInputElement).value = '2000'
    await slider.trigger('input')
    expect(wrapper.emitted('update:silenceMs')?.[0]).toEqual([2000])
  })
})

describe('VoiceModeControls (#22349)', () => {
  const mountModes = (connection: { connected: boolean } | null = null) =>
    mount(VoiceModeControls, {
      props: { mode: 'hands-free', language: 'en', connection },
      global: { ...global, mocks: { $t: (k: string) => k } },
    })

  it('offers the four modes in a labelled select and emits the chosen one', () => {
    const wrapper = mountModes()
    const select = wrapper.findComponent(BaseSelectMenu)
    expect((select.props('options') as { value: string }[]).map((o) => o.value)).toEqual([
      'walkie-talkie', 'hands-free', 'full-duplex', 'realtime-webrtc',
    ])
    expect(select.props('label')).toBe('chat.voice.conversationMode')
    select.vm.$emit('update:modelValue', 'full-duplex')
    expect(wrapper.emitted('update:mode')?.[0]).toEqual(['full-duplex'])
  })

  it.each([
    ['nothing is selected', '', true, 'webrtc'],
    ['the chosen provider has no key', 'openai', false, 'webrtc'],
    ['the chosen provider cannot take a WebRTC call', 'openai', true, 'websocket'],
    ['the provider is chosen and configured', 'openai', true, 'webrtc'],
  ])('offers realtime by provider name, or disabled: %s', async (label, selected, configured, transport) => {
    providers.body = { selected, providers: [{ id: 'openai', name: 'OpenAI Realtime', configured, transport }] }
    const wrapper = mountModes()
    await flushPromises()

    const options = wrapper.findComponent(BaseSelectMenu).props('options') as { label: string; disabled?: boolean }[]
    const usable = label === 'the provider is chosen and configured'
    expect(options[3].label.includes('OpenAI Realtime')).toBe(usable)
    expect(Boolean(options[3].disabled)).toBe(!usable)
    const off = selected ? 'chat.voice.realtimeProviderOff' : 'chat.voice.realtimeNotConfigured'
    if (!usable) expect(options[3].label).toBe(off)
  })

  it('says that the provider lookup failed, and offers realtime after a retry', async () => {
    providers.body = { selected: 'openai', providers: [{ id: 'openai', name: 'OpenAI Realtime', configured: true, transport: 'webrtc' }] }
    providers.down = true
    const wrapper = mountModes()
    await flushPromises()
    const notice = wrapper.get('[data-testid="voice-provider-failed"]')
    expect(notice.text()).toContain('common.errorBoundary.fetchError')
    const unknown = wrapper.findComponent(BaseSelectMenu).props('options') as { label: string }[]
    expect(unknown[3].label).toBe('chat.voice.realtimeWebrtc') // no list: nothing is said about the setting

    providers.down = false
    await notice.get('button').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="voice-provider-failed"]').exists()).toBe(false)
    const options = wrapper.findComponent(BaseSelectMenu).props('options') as { label: string }[]
    expect(options[3].label).toContain('OpenAI Realtime')
  })

  it('shows the language upper-cased', () => {
    expect(mountModes().get('[data-testid="voice-language"]').text()).toBe('EN')
  })

  it('shows the connection dot, named, only when there is a connection to report', () => {
    expect(mountModes().find('[data-testid="voice-connection"]').exists()).toBe(false)
    const dot = mountModes({ connected: true }).get('[data-testid="voice-connection"]')
    expect(dot.attributes('role')).toBe('img')
    expect(dot.attributes('aria-label')).toBe('chat.voice.connectionLabel')
    expect(dot.classes()).toContain('bg-[var(--aui-color-success)]')
  })
})

describe('VoiceConversationNotices: several notices (#22861)', () => {
  it('shows each with its own link and says which one was dismissed', async () => {
    const notices = [41, 42].map((recordingId) => ({
      tone: 'info' as const, messageKey: 'transcriber.queued.background', recordingId,
    }))
    const wrapper = mount(VoiceConversationNotices, {
      props: { error: null, showInsecureContext: false, origin: 'o', notices },
      global: { mocks: { $t: (key: string) => key }, stubs: { RouterLink: true } },
    })
    const shown = wrapper.findAll('[data-testid="voice-transcription"]')

    expect(shown).toHaveLength(2)
    await shown[1].get('button').trigger('click')
    expect(wrapper.emitted('dismiss-notice')).toEqual([[notices[1]]])
  })
})

describe('VoiceConversationNotices: realtime mode (#24187)', () => {
  it('asks about recognition only in a mode that uses the choice', async () => {
    browserSpeechChosen.value = false
    conversationMode.value = 'walkie-talkie'
    const wrapper = mount(VoiceConversationNotices, {
      props: { error: null, showInsecureContext: false, origin: 'o' },
      global: { ...global, stubs: { Icon: true, SpeechRecognitionNotice: true } },
    })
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
