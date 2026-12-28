// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// ChatInputStatusBar (#18243): the character counter appears with the first character, names the room left near
// the limit, and the recording and typing hints follow their props.
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

import ChatInputStatusBar from '../ChatInputStatusBar.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const base = { typingVisible: false, characterCount: 0, maxCharacters: 4000, nearLimit: false, voiceRecording: false }
const render = (props: Record<string, unknown> = {}) =>
  mount(ChatInputStatusBar, { props: { ...base, ...props }, global: { plugins: [i18n] } })

describe('ChatInputStatusBar', () => {
  it('shows no counter for an empty draft', () => {
    expect(render().find('[data-testid="character-count"]').exists()).toBe(false)
  })

  it('shows count/limit, with no room-left text below the limit zone', () => {
    const w = render({ characterCount: 182 })
    expect(w.get('[data-testid="character-count"]').text()).toBe('182/4000')
    expect(w.get('[data-testid="character-count"]').classes()).not.toContain('text-[var(--aui-color-warning-text)]')
  })

  it('names the room left and warns near the limit', () => {
    const w = render({ characterCount: 3870, nearLimit: true })
    const count = w.get('[data-testid="character-count"]')
    expect(count.text()).toBe('3870/4000 · 130 left')
    expect(count.classes()).toContain('text-[var(--aui-color-warning-text)]')
  })

  it('says by how much a draft is too long, and tells the screen reader once (#22202)', async () => {
    const w = render({ characterCount: 4000, nearLimit: true, overLimit: false })
    expect(w.get('[data-testid="over-limit"]').text()).toBe('')
    await w.setProps({ characterCount: 4112, overLimit: true })
    const count = w.get('[data-testid="character-count"]')
    expect(count.text()).toBe('4112/4000 · 112 over')
    expect(count.classes()).toContain('text-autobot-error')
    expect(w.get('[data-testid="over-limit"]').text()).toBe(en.chat.input.overLimit)
  })

  it('names Esc while a reply streams, and says when stopping it failed', () => {
    expect(render().text()).toContain(en.chat.input.keyboardHint)
    const w = render({ streaming: true, stopFailed: true })
    expect(w.text()).toContain(en.chat.input.stopHint)
    expect(w.get('[data-testid="stop-failed"]').text()).toBe(en.chat.input.stopFailed)
    expect(render().find('[data-testid="stop-failed"]').exists()).toBe(false)
  })

  it('names the hidden options that are active, in the Minimal-only note, and nothing when none is', () => {
    expect(render().find('[data-testid="hidden-active"]').exists()).toBe(false)
    const w = render({ hiddenActive: ['Overseer', 'Thinking'] })
    const note = w.get('[data-testid="hidden-active"]')
    expect(note.text()).toBe('Active: Overseer, Thinking')
    expect(note.classes()).toContain('only-min')
  })

  it('shows the typing and recording hints from their props', () => {
    const w = render({ typingVisible: true, voiceRecording: true })
    expect(w.text()).toContain(en.chat.input.typing)
    expect(w.text()).toContain(en.chat.input.recording)
  })
})
