// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * #24219: no voice mode starts the browser's recogniser unless an administrator has allowed it, whatever the
 * user chose. The keyboard shortcut and the microphone button of the composer both go through dictation.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope, ref, type EffectScope } from 'vue'

const m = vi.hoisted(() => ({ status: vi.fn() }))
vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (k: string) => k }),
}))
vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  useToast: () => ({ showToast: vi.fn() }),
}))
vi.mock('@ricky0123/vad-web', () => ({
  MicVAD: { new: async () => ({ start: () => undefined, destroy: () => undefined }) },
}))
vi.mock('@/composables/useVoiceOutput', () => ({
  useVoiceOutput: () => ({
    isSpeaking: ref(false),
    wsConnected: ref(false),
    unlockAudio: () => undefined,
    stopSpeaking: () => undefined,
    speakStreaming: () => undefined,
    flushStreaming: () => undefined,
    subscribeVoiceMessages: () => () => undefined,
    sendVoiceFrame: () => undefined,
  }),
}))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ language: ref('lv') }) }))
vi.mock('@/composables/useVoiceProfiles', () => ({ useVoiceProfiles: () => ({ effectiveVoiceId: ref('') }) }))
vi.mock('@/composables/useRealtimeVoice', () => ({
  useRealtimeVoice: () => ({
    connectionState: ref('idle'), errorMessage: ref(''), disconnectReason: ref(''), connect: vi.fn(),
    disconnect: vi.fn(), connectIfClosed: vi.fn(),
  }),
}))
vi.mock('@/models/controllers', () => ({ useChatController: () => ({ sendMessage: vi.fn() }) }))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => ({ sessions: [], currentSessionId: null }) }))
vi.mock('@/utils/ApiClient', () => ({ default: { callRaw: vi.fn(), call: m.status } }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: () => 1000 } }))

import {
  browserSpeechAllowed, browserSpeechFor, refreshBrowserSpeechAllowed, setBrowserSpeechChosen,
} from '../browserSpeech'
import { _resetForTests, useVoiceConversation, type ConversationMode } from '../useVoiceConversation'
import { useComposerVoice } from '../chat/useComposerVoice'
import { installMicrophone, removeMicrophone } from './microphoneFake'

class FakeRecognition {
  static made: FakeRecognition[] = []
  continuous = false
  interimResults = false
  lang = ''
  onstart: (() => void) | null = null
  onresult: ((event: unknown) => void) | null = null
  onend: (() => void) | null = null
  onerror: ((event: { error: string }) => void) | null = null
  start = () => this.onstart?.()
  stop = () => this.onend?.()
  abort = vi.fn()
  constructor() { FakeRecognition.made.push(this) }
}

const win = window as unknown as Record<string, unknown>
const MODES = ['walkie-talkie', 'full-duplex', 'hands-free', 'dictation'] as const
const allows = (allowed: boolean) => m.status.mockResolvedValue({ browser_recogniser_allowed: allowed })
let scope: EffectScope

/** One press in *mode*, or on the composer's microphone. */
function press(mode: ConversationMode | 'dictation') {
  if (mode === 'dictation') {
    scope.run(() => useComposerVoice(ref('')))!.toggleVoiceInput()
    return
  }
  const voice = useVoiceConversation()
  voice.micAccessAvailable.value = true
  voice.mode.value = mode
  voice.isActive.value = true
  voice.startListening()
}

beforeEach(() => {
  scope = effectScope()
  useVoiceConversation().cleanup()
  _resetForTests()
  m.status.mockReset()
  allows(false)
  browserSpeechFor('ada')
  setBrowserSpeechChosen(true)
  FakeRecognition.made = []
  win.SpeechRecognition = FakeRecognition
  installMicrophone()
})
afterEach(() => {
  scope.stop()
  useVoiceConversation().cleanup()
  setBrowserSpeechChosen(false)
  localStorage.clear()
  delete win.SpeechRecognition
  removeMicrophone()
})

// Hands-free never uses the browser's recogniser, so it has no "allowed" case.
describe.each(MODES)('%s with the user\'s switch on', (mode) => {
  it.each([
    ['forbidden', () => allows(false)],
    ['an answer without the field', () => m.status.mockResolvedValue({ configured: true, external: false })],
    ['no answer', () => m.status.mockRejectedValue(new Error('offline'))],
  ])('does not start the browser\'s recogniser: %s', async (_name, arrange) => {
    arrange()
    await refreshBrowserSpeechAllowed()

    press(mode)

    expect(FakeRecognition.made).toHaveLength(0)
  })
})

describe('allowed by the administrator and switched on by the user', () => {
  it.each(['walkie-talkie', 'full-duplex', 'dictation'] as const)('%s starts the browser\'s recogniser', async (mode) => {
    allows(true)
    await refreshBrowserSpeechAllowed()

    press(mode)

    expect(FakeRecognition.made).toHaveLength(1)
  })
})

describe('the permission', () => {
  it('allows nothing before the answer, and holds without a reload once it arrives', async () => {
    let answer: (status: object) => void = () => undefined
    m.status.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    const asking = refreshBrowserSpeechAllowed()
    press('dictation')
    expect(FakeRecognition.made).toHaveLength(0)

    answer({ browser_recogniser_allowed: true })
    await asking
    await vi.waitFor(() => expect(browserSpeechAllowed.value).toBe(true))
    press('walkie-talkie')

    expect(FakeRecognition.made).toHaveLength(1)
  })

  it('is asked at a sign-in of someone who had switched it on', async () => {
    allows(true)
    browserSpeechFor('ada')

    await vi.waitFor(() => expect(browserSpeechAllowed.value).toBe(true))
  })

  it.each(['full-duplex', 'dictation'] as const)('withdrawn since it was asked, stops %s', async (mode) => {
    allows(true)
    await refreshBrowserSpeechAllowed()
    allows(false)

    press(mode)

    await vi.waitFor(() => expect(FakeRecognition.made[0].abort).toHaveBeenCalled())
  })
})
