// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The tool approval is a modal a person must answer (#4952, #18225): Escape denies, the backdrop does nothing,
 * Deny has the first focus, and the global shortcuts (Ctrl+K, Ctrl+N) do nothing behind it.
 */
import { describe, it, expect, vi, beforeAll, afterEach } from 'vitest'
import { defineComponent, ref } from 'vue'
import { mount, type VueWrapper } from '@vue/test-utils'
import ToolApprovalDialog from '../ToolApprovalDialog.vue'
import { useGlobalShortcuts } from '@/composables/useGlobalShortcuts'
import i18n, { loadLocaleMessages } from '@/i18n'

const createNewSession = vi.hoisted(() => vi.fn())
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => ({ sessions: [], createNewSession }) }))

const approval = { tool_name: 'bash', risk_level: 'high', reason: 'writes a file', arguments: {}, timeout_seconds: 60 }
let wrapper: VueWrapper | undefined

function mountDialog(submitting = false) {
  wrapper = mount(ToolApprovalDialog, {
    props: { approval: approval as never, secondsLeft: 60, submitting },
    global: { plugins: [i18n], stubs: { transition: false } },
    attachTo: document.body,
  })
  return wrapper
}

const find = (selector: string) => document.body.querySelector<HTMLElement>(selector)
const pressCtrl = (key: string) =>
  document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key, ctrlKey: true, bubbles: true }))

beforeAll(() => loadLocaleMessages('en'))

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  document.body.replaceChildren()
})

describe('ToolApprovalDialog', () => {
  it('denies on Escape and not on a backdrop click', async () => {
    const dialog = mountDialog()
    find('.aui-dialog-overlay')!.click()
    expect(dialog.emitted('deny')).toBeUndefined()

    find('[role="alertdialog"]')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    expect(dialog.emitted('deny')).toHaveLength(1)
    expect(dialog.emitted('approve')).toBeUndefined()
  })

  it('sends no second answer on Escape while one is being sent', () => {
    const dialog = mountDialog(true)
    find('[role="alertdialog"]')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    expect(dialog.emitted('deny')).toBeUndefined()
  })

  it('gives Deny the first focus', async () => {
    mountDialog()
    await vi.waitFor(() => expect(document.activeElement).toBe(find('[data-testid="tool-deny"]')))
  })

  it('keeps the global shortcuts from acting until it is gone', async () => {
    const open = vi.fn()
    const shortcuts = mount(
      defineComponent({
        setup: () => useGlobalShortcuts({ commandPaletteRef: ref({ open }) }),
        template: '<div />',
      }),
      { attachTo: document.body },
    )
    const dialog = mountDialog()
    await vi.waitFor(() => expect(document.activeElement).toBe(find('[data-testid="tool-deny"]')))
    pressCtrl('k')
    pressCtrl('n')
    expect(open).not.toHaveBeenCalled()
    expect(createNewSession).not.toHaveBeenCalled()

    dialog.unmount()
    wrapper = undefined
    pressCtrl('k')
    pressCtrl('n')
    expect(open).toHaveBeenCalledTimes(1)
    expect(createNewSession).toHaveBeenCalledTimes(1)
    shortcuts.unmount()
  })
})
