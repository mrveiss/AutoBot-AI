// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Ctrl/Cmd+Shift+Space (#20100): presses the microphone button on screen, once per key press, from inside a text
// field too, and does nothing where there is none. The command palette lists it.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { defineComponent, nextTick, ref } from 'vue'
import { mount, enableAutoUnmount } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import CommandPalette from '@/components/CommandPalette.vue'
import ChatComposerActions from '@/components/chat/ChatComposerActions.vue'
import VoiceMicButton from '@/components/chat/VoiceMicButton.vue'
import { useGlobalShortcuts } from '../useGlobalShortcuts'
import { VOICE_SHORTCUT_ARIA } from '../voiceShortcut'

vi.mock('@/components/chat/McpPromptPicker.vue', () => ({ default: { name: 'McpPromptPicker', template: '<span />' } }))

enableAutoUnmount(afterEach)

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div />' } }] })

/** A microphone button as the page renders one; returns the spy its click reaches. */
function microphone(attributes: Record<string, string> = {}) {
  const button = document.createElement('button')
  button.setAttribute('aria-keyshortcuts', VOICE_SHORTCUT_ARIA)
  for (const [name, value] of Object.entries(attributes)) button.setAttribute(name, value)
  const clicked = vi.fn()
  button.addEventListener('click', clicked)
  document.body.appendChild(button)
  return clicked
}

function press(init: KeyboardEventInit = { ctrlKey: true }, target: EventTarget = document): KeyboardEvent {
  const event = new KeyboardEvent('keydown', { key: ' ', shiftKey: true, bubbles: true, cancelable: true, ...init })
  target.dispatchEvent(event)
  return event
}

describe('the voice input shortcut', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    mount(
      defineComponent({
        setup() {
          useGlobalShortcuts({ commandPaletteRef: ref(null) })
          return () => null
        },
      }),
      { global: { plugins: [router] } },
    )
  })
  afterEach(() => { document.body.innerHTML = '' })

  it.each([{ ctrlKey: true }, { metaKey: true }])('presses the microphone button to start and to stop (%o)', (keys) => {
    const clicked = microphone()
    expect(clicked).not.toHaveBeenCalled() // nothing before the keys
    expect(press(keys).defaultPrevented).toBe(true)
    press(keys)
    expect(clicked).toHaveBeenCalledTimes(2)
  })

  it('works while a text field has focus, and a plain space is left to the field', () => {
    const clicked = microphone()
    const field = document.body.appendChild(document.createElement('textarea'))
    field.focus()
    expect(press({ shiftKey: false }, field).defaultPrevented).toBe(false)
    expect(press({}, field).defaultPrevented).toBe(false) // Shift+Space types a space
    expect(clicked).not.toHaveBeenCalled()
    press({ ctrlKey: true }, field)
    expect(clicked).toHaveBeenCalledTimes(1)
  })

  it('acts once while the keys are held', () => {
    const clicked = microphone()
    press()
    press({ ctrlKey: true, repeat: true })
    press({ ctrlKey: true, repeat: true })
    expect(clicked).toHaveBeenCalledTimes(1)
  })

  it('leaves the keys alone where there is no microphone button', () => {
    expect(press().defaultPrevented).toBe(false)
  })

  it('presses the voice conversation button before the composer one, and a running dictation before both', () => {
    const composer = microphone()
    const conversation = microphone({ 'data-voice-conversation': '' })
    press()
    expect(conversation).toHaveBeenCalledTimes(1)
    expect(composer).not.toHaveBeenCalled()
    const recording = microphone({ 'aria-pressed': 'true' })
    press()
    expect(recording).toHaveBeenCalledTimes(1)
    expect(conversation).toHaveBeenCalledTimes(1)
  })

  it('acts once with the microphone button focused, the release of Space included', () => {
    const clicked = microphone()
    const button = document.querySelector('button')!
    // As a browser that clicks a button on the release of Space does
    button.addEventListener('keyup', (event) => { if (!event.defaultPrevented) button.click() })
    button.focus()
    const release = () => {
      const event = new KeyboardEvent('keyup', { key: ' ', bubbles: true, cancelable: true })
      button.dispatchEvent(event)
      return event
    }
    press({ ctrlKey: true }, button)
    expect(release().defaultPrevented).toBe(true)
    expect(clicked).toHaveBeenCalledTimes(1)
    expect(release().defaultPrevented).toBe(false) // one release only

    press({ ctrlKey: true }, button)
    window.dispatchEvent(new Event('blur'))
    expect(release().defaultPrevented).toBe(false)
  })

  it('does not act on a button behind an open dialog, and does on one inside it', () => {
    const behind = microphone()
    const dialog = document.body.appendChild(document.createElement('div'))
    dialog.setAttribute('aria-modal', 'true')
    expect(press().defaultPrevented).toBe(false)
    expect(behind).not.toHaveBeenCalled()
    const inside = microphone({ 'data-voice-conversation': '' })
    dialog.appendChild(document.body.lastElementChild!)
    press()
    expect(inside).toHaveBeenCalledTimes(1)
    expect(behind).not.toHaveBeenCalled()
  })

  it('reaches the two real microphone buttons', () => {
    const composerProps = { disabled: false, voiceRecording: false, imageGenerating: false, emojiOpen: false, quickActions: [] }
    const composer = mount(ChatComposerActions, { props: composerProps, attachTo: document.body, global: { plugins: [i18n] } })
    press()
    expect(composer.emitted('voice')).toHaveLength(1)

    const props = { state: 'idle' as const, icon: 'microphone' as const, label: 'Tap to speak', hint: '' }
    const conversation = mount(VoiceMicButton, { props, attachTo: document.body })
    press()
    expect(conversation.emitted('click')).toHaveLength(1)
    expect(composer.emitted('voice')).toHaveLength(1)
  })
})

describe('the command palette', () => {

  async function opened() {
    const palette = mount(CommandPalette, { global: { plugins: [createPinia(), router, i18n] } })
    ;(palette.vm as unknown as { open: () => void }).open()
    await nextTick()
    return palette
  }

  afterEach(() => { document.body.innerHTML = '' })

  it('lists voice input with its keys where there is a microphone button', async () => {
    microphone()
    await opened()
    expect(document.body.textContent).toContain(en.commands.voiceInputDesc)
    expect(document.body.textContent).toMatch(/(Ctrl|⌘)\+Shift\+Space/)
  })

  it('does not list it where there is none', async () => {
    await opened()
    expect(document.body.textContent).not.toContain(en.commands.voiceInputDesc)
  })
})
