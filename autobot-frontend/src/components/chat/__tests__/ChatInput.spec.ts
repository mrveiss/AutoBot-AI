// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// ChatInput (#18243): the orchestrator wires its parts together -- draft, send, the shared Knowledge state, the
// Overseer injection, the emoji picker and the file input. Behaviour of each part is pinned in its own spec.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import { nextTick, ref } from 'vue'
import en from '@/i18n/locales/en.json'

const m = vi.hoisted(() => ({ sendMessage: vi.fn(), toggleOverseer: vi.fn(), stop: vi.fn() }))

vi.mock('@/models/controllers', () => ({ useChatController: () => ({ sendMessage: m.sendMessage }) }))
vi.mock('@/composables/useVoiceOutput', () => ({ useVoiceOutput: () => ({ unlockAudio: vi.fn() }) }))
vi.mock('@/composables/usePreferences', () => ({ usePreferences: () => ({ reasoningEffort: { value: 'auto' } }) }))
vi.mock('@/composables/useStopGeneration', () => ({ useStopGeneration: () => ({ stopping: ref(false), failed: ref(false), stop: m.stop }) }))
vi.mock('@/composables/useSlashCommands', async () => {
  const { ref: r, computed } = await import('vue')
  const noop = vi.fn()
  return {
    useSlashCommands: () => ({
      suggestions: r([]), showDropdown: computed(() => false), selectedIndex: r(0), onInput: noop, moveUp: noop, moveDown: noop,
      applyPreset: noop, confirmSelection: noop, setSelectedIndex: noop, close: noop, fetchPresets: noop,
    }),
  }
})
vi.mock('@/composables/chat/useChatModelSelection', async () => {
  const { ref: r, computed } = await import('vue')
  return {
    useChatModelSelection: () => ({
      selectedModel: r(''), pickerModels: computed(() => []), overrideFields: computed(() => ({})), fetchModels: vi.fn(),
      error: r('Network Error'),
    }),
  }
})
vi.mock('@/composables/useThinkingMode', async () => {
  const { ref: r } = await import('vue')
  return {
    BUDGET_STEPS: [1000, 5000], BUDGET_STEP_LABELS: { 1000: '1k', 5000: '5k' },
    useThinkingMode: () => ({ enabled: r(false), budgetTokens: r(5000), load: vi.fn(), toggle: vi.fn(), setBudget: vi.fn() }),
  }
})

import ChatInput from '../ChatInput.vue'
import { useChatStore } from '@/stores/useChatStore'
import { useRuntimeFeaturesStore } from '@/stores/useRuntimeFeaturesStore'
import { resetChatKnowledgeState, useChatKnowledge } from '@/composables/chat/useChatKnowledge'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const stub = (name: string) => ({ name, template: `<span data-stub="${name}" />` })

const TEN_MB = 10 * 1024 * 1024

function render(overseer = false, limit: number | null = TEN_MB) {
  setActivePinia(createPinia())
  useRuntimeFeaturesStore().chatAttachmentMaxBytes = limit
  return mount(ChatInput, {
    attachTo: document.body,
    global: {
      plugins: [i18n],
      provide: { overseerEnabled: ref(overseer), toggleOverseer: m.toggleOverseer, submitOverseerQuery: async () => true },
      stubs: {
        VisionAnalysisModal: stub('vision'), PresetManagementModal: stub('presets'), TranslationShortcutPanel: stub('translate'),
        McpPromptPicker: stub('mcp'), ChatImageGenDialog: stub('imagegen'), Teleport: true,
      },
    },
  })
}
const textarea = (w: ReturnType<typeof render>) => w.get('#chat-message-input')

beforeEach(() => {
  m.sendMessage.mockReset().mockResolvedValue('id')
  m.toggleOverseer.mockReset()
  m.stop.mockReset()
  setActivePinia(createPinia())
  resetChatKnowledgeState()
})

describe('ChatInput', () => {
  it('labels the textarea, describes it by its help text and starts with the idle placeholder', () => {
    const w = render()
    const input = textarea(w)
    expect(input.attributes('placeholder')).toBe(en.chat.input.typeMessage)
    expect(input.attributes('aria-describedby')).toBe('chat-input-help')
    expect(w.get('label[for="chat-message-input"]').text()).toBe(en.chat.input.chatMessage)
    w.unmount()
  })

  it('enables Send once there is text, and Enter sends it with use_knowledge on and clears the box', async () => {
    const w = render()
    const send = () => w.get(`[aria-label="${en.chat.input.sendMessage}"]`)
    expect(w.find(`[aria-label="${en.chat.input.sendMessage}"]`).exists()).toBe(false)
    await textarea(w).setValue('Hello, AutoBot!')
    expect(send().attributes('disabled')).toBeUndefined()
    await textarea(w).trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(m.sendMessage).toHaveBeenCalledWith('Hello, AutoBot!', expect.objectContaining({ use_knowledge: true }))
    expect((textarea(w).element as HTMLTextAreaElement).value).toBe('')
    w.unmount()
  })

  it('the Use Knowledge chip writes the state the header reads, and the send carries it', async () => {
    const w = render()
    await w.get('[data-testid="toggle-knowledge"] button').trigger('click')
    expect(useChatKnowledge().enabled.value).toBe(false)
    await textarea(w).setValue('hi')
    await textarea(w).trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(m.sendMessage).toHaveBeenCalledWith('hi', expect.objectContaining({ use_knowledge: false }))
    w.unmount()
  })

  it('the Overseer chip calls the injected toggle and shows the injected state', async () => {
    const w = render(true)
    const chip = w.get('[data-testid="toggle-overseer"] button')
    expect(chip.attributes('aria-pressed')).toBe('true')
    await chip.trigger('click')
    expect(m.toggleOverseer).toHaveBeenCalledTimes(1)
    w.unmount()
  })

  it('passes the model-list fetch error to the picker, which announces it localized', () => {
    const w = render()
    expect(w.get('[role="status"]').text()).toBe('Model list unavailable')
    w.unmount()
  })

  it('opens the emoji picker from its button and inserts the pick into the draft', async () => {
    const w = render()
    await textarea(w).setValue('ab')
    ;(textarea(w).element as HTMLTextAreaElement).setSelectionRange(1, 1)
    await w.get(`[aria-label="${en.chat.input.addEmoji}"]`).trigger('click')
    expect(w.find('[role="dialog"]').exists()).toBe(true)
    await w.get(`[aria-label="${en.chat.input.emoji.u1f525}"]`).trigger('click')
    expect((textarea(w).element as HTMLTextAreaElement).value).toBe('a🔥b')
    expect(w.find('[role="dialog"]').exists()).toBe(false)
    w.unmount()
  })

  it('closes the emoji picker on an outside click, not on a click inside it or on its own button', async () => {
    const w = render()
    const trigger = w.get(`[aria-label="${en.chat.input.addEmoji}"]`)
    await trigger.trigger('click')
    await w.get('[role="dialog"]').trigger('click')
    expect(w.find('[role="dialog"]').exists()).toBe(true)
    document.body.click()
    await flushPromises()
    expect(w.find('[role="dialog"]').exists()).toBe(false)
    w.unmount()
  })

  it('Attach opens the hidden file input', async () => {
    const w = render()
    const input = w.get('input[type="file"]').element as HTMLInputElement
    const click = vi.spyOn(input, 'click')
    await w.get(`[aria-label="${en.chat.input.attachFile}"]`).trigger('click')
    expect(click).toHaveBeenCalledTimes(1)
    w.unmount()
  })
})

describe('files dropped on the composer (#22202)', () => {
  /** jsdom has no DragEvent: a plain event with a `dataTransfer`. */
  const drag = async (w: ReturnType<typeof render>, type: string, files: File[] = []) =>
    textarea(w).trigger(type, { dataTransfer: { types: ['Files'], files } })

  it('shows what can be dropped while files are over the card', async () => {
    const w = render()
    expect(w.text()).not.toContain(en.chat.input.dropTitle)
    await drag(w, 'dragenter')
    expect(w.get('[data-slot="drop-zone-prompt"]').text()).toContain(en.chat.input.dropTitle)
    expect(w.get('[data-slot="drop-zone-hint"]').text()).toContain('10 MB')
    w.unmount()
  })

  it('names no size until the server has said its limit, and checks it from then on', async () => {
    const w = render(false, null)
    await drag(w, 'dragenter')
    expect(w.get('[data-slot="drop-zone-hint"]').text()).toBe(en.chat.input.dropHintTypes)

    useRuntimeFeaturesStore().chatAttachmentMaxBytes = TEN_MB // it answers after the message box is there
    await nextTick()
    expect(w.get('[data-slot="drop-zone-hint"]').text()).toContain('10 MB')
    const big = new File(['x'], 'big.pdf')
    Object.defineProperty(big, 'size', { value: TEN_MB + 1 })
    await drag(w, 'drop', [big])
    expect(w.get('[data-testid="composer-upload"]').text()).toContain('over 10 MB')
    w.unmount()
  })

  it('checks them as it checks picked ones, and names a refused one in the list', async () => {
    const w = render()
    const big = new File(['x'], 'big.pdf')
    Object.defineProperty(big, 'size', { value: TEN_MB + 1 })
    await drag(w, 'drop', [new File(['x'], 'setup.exe'), big])
    const rows = w.findAll('[data-testid="composer-upload"]').map((row) => row.text())
    expect(rows).toEqual([
      expect.stringMatching(new RegExp(`setup\\.exe.*${en.chat.input.refusedType}`)),
      expect.stringMatching(/big\.pdf.*Failed · over 10 MB/),
    ])
    w.unmount()
  })
})

describe('while a reply streams (#22202)', () => {
  async function streaming() {
    const w = render()
    useChatStore().createNewSession('t', 'session-1')
    useChatStore().setTyping(true)
    await flushPromises()
    return w
  }

  it('the next message can be written, Enter does not send it, and Send is Stop', async () => {
    const w = await streaming()
    await textarea(w).setValue('next')
    expect(textarea(w).attributes('disabled')).toBeUndefined()
    await textarea(w).trigger('keydown', { key: 'Enter' })
    expect(m.sendMessage).not.toHaveBeenCalled()
    await w.get('[data-testid="stop-generating"]').trigger('click')
    expect(m.stop).toHaveBeenCalledTimes(1)
    w.unmount()
  })

  it('Esc in the composer stops it, but not when it closed a menu, nor when nothing streams', async () => {
    const w = await streaming()
    const escape = (prevented = false) => {
      const event = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
      if (prevented) event.preventDefault()
      textarea(w).element.dispatchEvent(event)
    }
    escape(true)
    expect(m.stop).not.toHaveBeenCalled()
    escape()
    expect(m.stop).toHaveBeenCalledTimes(1)
    useChatStore().setTyping(false)
    await flushPromises()
    escape()
    expect(m.stop).toHaveBeenCalledTimes(1)
    w.unmount()
  })

  it('Esc closes the emoji picker first, and Esc of an input method stops nothing', async () => {
    const w = await streaming()
    await w.get(`[aria-label="${en.chat.input.addEmoji}"]`).trigger('click')
    await textarea(w).trigger('keydown', { key: 'Escape' })
    expect(w.find('[role="dialog"]').exists()).toBe(false)
    textarea(w).element.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 229, bubbles: true }))
    expect(m.stop).not.toHaveBeenCalled()
    await textarea(w).trigger('keydown', { key: 'Escape' })
    expect(m.stop).toHaveBeenCalledTimes(1)
    w.unmount()
  })

  it('the focus goes to the text box when the reply ends under it, so Esc and typing go on working', async () => {
    const w = await streaming()
    ;(w.get('[data-testid="stop-generating"]').element as HTMLButtonElement).focus()
    useChatStore().setTyping(false)
    await flushPromises()
    expect(document.activeElement).toBe(textarea(w).element)
    w.unmount()
  })

  it('the tools that add a message of their own wait until the reply has ended', async () => {
    const w = await streaming()
    const off = (label: string) => w.get(`[aria-label="${label}"]`).attributes('disabled') !== undefined
    const { analyzeImage, generateImage, attachFile } = en.chat.input
    expect([off(analyzeImage), off(generateImage), off(attachFile)]).toEqual([true, true, false])
    useChatStore().setTyping(false)
    await flushPromises()
    expect([off(analyzeImage), off(generateImage)]).toEqual([false, false])
    w.unmount()
  })
})
