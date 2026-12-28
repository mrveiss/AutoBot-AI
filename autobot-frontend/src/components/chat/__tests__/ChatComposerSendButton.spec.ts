// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// ChatComposerSendButton (#18243): the accessible name follows the state, a send emits once, and a disabled or
// loading button does not.
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import ChatComposerSendButton from '../ChatComposerSendButton.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const render = (props: Record<string, unknown>) =>
  mount(ChatComposerSendButton, { props, attachTo: document.body, global: { plugins: [i18n] } })

describe('ChatComposerSendButton', () => {
  it.each([
    [{ canSend: false, sending: false }, en.chat.input.enterMessage, true],
    [{ canSend: true, sending: false }, en.chat.input.sendMessage, false],
    [{ canSend: true, sending: true }, en.chat.input.sending, true],
    [{ canSend: false, sending: false, overLimit: true }, en.chat.input.overLimit, true],
    [{ canSend: false, sending: true, streaming: true }, en.chat.stopGenerating, false],
    [{ canSend: false, sending: true, streaming: true, stopping: true }, en.chat.stopGenerating, true],
  ])('%j is named %s and is disabled=%s', (props, name, disabled) => {
    const w = render(props)
    expect(w.attributes('aria-label')).toBe(name)
    expect(w.attributes('disabled') !== undefined).toBe(disabled)
    w.unmount()
  })

  it('emits send on click when it can send', async () => {
    const w = render({ canSend: true, sending: false })
    await w.trigger('click')
    expect(w.emitted('send')).toHaveLength(1)
    w.unmount()
  })

  it('is Stop while a reply streams, and Send again after it, as one element that keeps the focus (#22202)', async () => {
    const w = render({ canSend: true, sending: false })
    const button = w.element as HTMLButtonElement
    button.focus()
    await w.setProps({ canSend: false, sending: true, streaming: true })
    expect(w.text()).toBe(en.chat.input.stop)
    expect(document.activeElement).toBe(button)
    await w.trigger('click')
    expect([w.emitted('stop'), w.emitted('send')]).toEqual([[[]], undefined])
    await w.setProps({ canSend: true, sending: false, streaming: false })
    expect(w.element).toBe(button)
    expect(w.text()).toBe('')
    w.unmount()
  })

  it('does not stop on the second click of a double click on Send', async () => {
    const w = render({ canSend: false, sending: true, streaming: true })
    const click = (detail: number) => w.element.dispatchEvent(new MouseEvent('click', { detail, bubbles: true }))
    click(2)
    expect(w.emitted('stop')).toBeUndefined()
    click(1)
    expect(w.emitted('stop')).toHaveLength(1)
    w.unmount()
  })

  it('hands the focus over when it can do nothing: a disabled button would drop it', async () => {
    const w = render({ canSend: false, sending: true, streaming: true })
    await w.setProps({ stopping: true })
    expect(w.emitted('unavailable')).toBeUndefined() // the focus was elsewhere
    await w.setProps({ stopping: false })
    ;(w.element as HTMLButtonElement).focus()
    await w.setProps({ streaming: false, sending: false }) // the reply ended and there is no draft
    expect(w.emitted('unavailable')).toHaveLength(1)
    w.unmount()
  })

  it('shows the queued count only while idle and something is queued', () => {
    expect(render({ canSend: true, sending: false }).find('[data-testid="send-queue-count"]').exists()).toBe(false)
    const w = render({ canSend: true, sending: false, queueLength: 3 })
    expect(w.get('[data-testid="send-queue-count"]').text()).toBe('3')
    expect(w.classes()).toContain('animate-pulse')
    w.unmount()
  })
})
