// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// DeleteConversationDialog (#18243): a failed preview is shown as an error in the dialog, not as an empty one.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import DeleteConversationDialog from '../DeleteConversationDialog.vue'

const h = vi.hoisted(() => ({ user: { isAdmin: true } }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => h.user }))
beforeEach(() => {
  h.user.isAdmin = true
})

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const render = (props: Record<string, unknown> = {}) =>
  mount(DeleteConversationDialog, {
    props: { visible: true, sessionId: 's1', fileStats: null, kbFacts: null, ...props },
    attachTo: document.body,
    global: { plugins: [i18n] },
  })

describe('DeleteConversationDialog preview failure', () => {
  it('shows the error alert, and still offers deleting, when the preview failed', async () => {
    const w = render({ previewFailed: true })
    await flushPromises()
    expect(document.body.textContent).toContain(en.chat.sidebar.previewFailed)
    expect(document.querySelector('[role="alert"]')).not.toBeNull()
    w.unmount()
  })

  it('shows no error when the preview simply had nothing', async () => {
    const w = render({ previewFailed: false })
    await flushPromises()
    expect(document.body.textContent).not.toContain(en.chat.sidebar.previewFailed)
    w.unmount()
  })
})

describe('DeleteConversationDialog transfer choices (#24161)', () => {
  const fileStats = { total_files: 2, total_size_bytes: 4 }
  const radio = (value: string) => document.querySelector<HTMLInputElement>(`input[value="${value}"]`)
  const confirmButton = () =>
    [...document.querySelectorAll('button')].find((b) =>
      [en.chat.deleteDialog.title, en.chat.deleteDialog.deleting].includes(b.textContent!.trim()),
    )!

  it('offers no transfer to someone who is not an administrator', async () => {
    h.user.isAdmin = false
    const w = render({ fileStats })
    await flushPromises()
    expect(radio('delete')).not.toBeNull()
    expect(radio('transfer_kb')).toBeNull()
    expect(radio('transfer_shared')).toBeNull()
    w.unmount()
  })

  it('keeps the chosen option after a refusal, however long it takes', async () => {
    vi.useFakeTimers()
    const w = render({ fileStats, failures: 0 })
    radio('transfer_shared')!.click()
    await flushPromises()
    confirmButton().click()
    await vi.advanceTimersByTimeAsync(5000)
    expect(confirmButton().disabled).toBe(true)
    await w.setProps({ failures: 1 })
    expect(confirmButton().disabled).toBe(false)
    expect(radio('transfer_shared')!.checked).toBe(true)
    confirmButton().click()
    expect(w.emitted('confirm')!.map((args) => args[0])).toEqual(['transfer_shared', 'transfer_shared'])
    vi.useRealTimers()
    w.unmount()
  })

  it('sends the categories a person typed as the tags the server reads', async () => {
    const w = render({ fileStats })
    radio('transfer_kb')!.click()
    await flushPromises()
    const field = document.querySelector<HTMLInputElement>('input[type="text"]')!
    field.value = 'billing, 2026 ,'
    field.dispatchEvent(new Event('input'))
    confirmButton().click()
    expect(w.emitted('confirm')![0][1]).toEqual({ tags: ['billing', '2026'] })
    w.unmount()
  })

  it('offers no text-extraction choice, which the server does not read (#24251)', async () => {
    const w = render({ fileStats })
    radio('transfer_kb')!.click()
    await flushPromises()
    expect(document.querySelectorAll('input[type="checkbox"]')).toHaveLength(0)
    w.unmount()
  })

  it('keeps the ticks when the facts are read again after a refusal (#24251)', async () => {
    const fact = (id: string, important = false) => ({ id, content: id, important, preserve: false })
    const w = render({ kbFacts: [fact('f1'), fact('f2'), fact('f3')], failures: 0 })
    await flushPromises()
    const boxes = () => [...document.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')]
    boxes()[0].click()
    boxes()[1].click()
    await flushPromises()
    await w.setProps({ kbFacts: [fact('f1'), fact('f3', true)], failures: 1 }) // f2 is gone, f3 was marked elsewhere
    expect(boxes().map((box) => box.checked)).toEqual([true, true])
    confirmButton().click()
    expect(w.emitted('confirm')![0][2]).toEqual(['f1', 'f3'])
    w.unmount()
  })

  it('goes back to deleting the files once the parent has closed it', async () => {
    const w = render({ fileStats })
    radio('transfer_shared')!.click()
    await w.setProps({ visible: false })
    await w.setProps({ visible: true })
    await flushPromises()
    expect(radio('delete')!.checked).toBe(true)
    w.unmount()
  })
})
