// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #20110: a recording says which model transcribed it, and why it was not the wanted one. */
import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import RecordingNotices from '@/components/transcriber/RecordingNotices.vue'
import type { Recording } from '@/composables/transcriber/useTranscriberApi'

vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ isAdmin: true }) }))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })

function notices(note: string) {
  const recording = { speech_model: 'base-model', speech_model_note: note } as Recording
  return mount(RecordingNotices, { props: { recording }, global: { plugins: [i18n] } }).text()
}

describe('RecordingNotices.vue speech model notes', () => {
  it('says the language model is not installed', () => {
    const expected = en.transcriber.notices.languageModelNotInstalled.replace('{model}', 'base-model')
    expect(notices('language_model_not_installed')).toContain(expected)
  })

  it('links to the download when the model is not installed', () => {
    expect(notices('language_model_not_installed')).toContain(en.speechRecognition.modelLink)
    expect(notices('load_failed')).not.toContain(en.speechRecognition.modelLink)
  })

  it.each(['insufficient_memory', 'load_failed'])('keeps the smaller-model text for %s', (note) => {
    expect(notices(note)).toBe(en.transcriber.notices.smallerModel.replace('{model}', 'base-model'))
  })
})

describe('RecordingNotices.vue turns that were not recognised (#24187)', () => {
  it('names each turn with its reason', () => {
    const recording = {
      unrecognised_turns: [
        [3, 6, 'provider_failed'],
        [65, 70, 'provider_failed'],
      ],
    } as Recording
    const text = mount(RecordingNotices, { props: { recording }, global: { plugins: [i18n] } }).text()

    expect(text).toContain('0:03-0:06, 1:05-1:10')
    expect(text).toContain(en.transcriber.notices.unrecognisedReason.provider_failed)
  })
})

describe('RecordingNotices.vue in a language without these texts (#22302)', () => {
  const untranslated = createI18n({
    legacy: false,
    locale: 'lv',
    fallbackLocale: 'en',
    messages: { en, lv: {} as typeof en },
    missingWarn: false,
    fallbackWarn: false,
  })

  it('shows the true reason in English, not another one', () => {
    const recording = { unrecognised_turns: [[3, 6, 'no_speech_detected']] } as Recording
    const text = mount(RecordingNotices, { props: { recording }, global: { plugins: [untranslated] } }).text()

    expect(text).toContain(en.transcriber.notices.unrecognisedReason.no_speech_detected)
  })
})

describe('RecordingNotices.vue separation in parts (#23944)', () => {
  const shown = (separation_windows: number | null) =>
    mount(RecordingNotices, {
      props: { recording: { separation_status: 'ran', separation_windows } as Recording },
      global: { plugins: [i18n] },
    }).text()

  it('says the speakers were separated in parts', () => {
    expect(shown(3)).toBe(en.transcriber.notices.separatedInWindows.replace('{parts}', '3'))
  })

  it.each([1, null])('says nothing for a recording separated in one run (%s)', (windows) => {
    expect(shown(windows)).toBe('')
  })
})

describe('RecordingNotices.vue fewer speakers than asked for (#23944)', () => {
  it('says how many were asked for', () => {
    const recording = { separation_status: 'ran', separation_requested_speakers: 5 } as Recording
    const text = mount(RecordingNotices, { props: { recording }, global: { plugins: [i18n] } }).text()

    expect(text).toBe(en.transcriber.notices.fewerSpeakersThanRequested.replace('{requested}', '5'))
  })
})
