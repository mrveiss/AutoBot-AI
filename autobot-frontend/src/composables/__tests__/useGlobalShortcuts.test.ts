// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest'
import { defineComponent, ref, nextTick } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createRouter, createWebHashHistory } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import { useGlobalShortcuts } from '../useGlobalShortcuts'
import { useChatStore } from '@/stores/useChatStore'
import { companySessionKey, PERSONAL_SESSION_KEY } from '@/stores/chatSurfaceSession'
import { navigateTo } from '@/test/utils/navigate'

function makeKeyEvent(key: string, opts: { ctrlKey?: boolean; metaKey?: boolean; shiftKey?: boolean } = {}): KeyboardEvent {
  return new KeyboardEvent('keydown', {
    key,
    ctrlKey: opts.ctrlKey ?? false,
    metaKey: opts.metaKey ?? false,
    shiftKey: opts.shiftKey ?? false,
    bubbles: true,
    cancelable: true
  })
}

describe('useGlobalShortcuts', () => {
  let router: ReturnType<typeof createRouter>

  beforeEach(() => {
    setActivePinia(createPinia())
    router = createRouter({
      history: createWebHashHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/chat', component: { template: '<div />' } }
      ]
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('Ctrl+K opens command palette', async () => {
    const openSpy = vi.fn()
    const commandPaletteRef = ref<{ open: () => void } | null>({ open: openSpy })

    const TestComp = defineComponent({
      setup() {
        useGlobalShortcuts({ commandPaletteRef })
        return {}
      },
      template: '<div />'
    })

    mount(TestComp, { global: { plugins: [router] } })
    await nextTick()

    document.dispatchEvent(makeKeyEvent('k', { ctrlKey: true }))

    expect(openSpy).toHaveBeenCalledTimes(1)
  })

  it('Meta+K opens command palette', async () => {
    const openSpy = vi.fn()
    const commandPaletteRef = ref<{ open: () => void } | null>({ open: openSpy })

    const TestComp = defineComponent({
      setup() {
        useGlobalShortcuts({ commandPaletteRef })
        return {}
      },
      template: '<div />'
    })

    mount(TestComp, { global: { plugins: [router] } })
    await nextTick()

    document.dispatchEvent(makeKeyEvent('k', { metaKey: true }))

    expect(openSpy).toHaveBeenCalledTimes(1)
  })

  it('Ctrl+N creates new session and navigates to /chat', async () => {
    const commandPaletteRef = ref<{ open: () => void } | null>(null)

    const { useChatStore } = await import('@/stores/useChatStore')
    const TestComp = defineComponent({
      setup() {
        useGlobalShortcuts({ commandPaletteRef })
        return {}
      },
      template: '<div />'
    })

    mount(TestComp, { global: { plugins: [router] } })
    await nextTick()

    const chatStore = useChatStore()
    const createSpy = vi.spyOn(chatStore, 'createNewSession')
    const pushSpy = vi.spyOn(router, 'push').mockResolvedValue(undefined)

    document.dispatchEvent(makeKeyEvent('n', { ctrlKey: true }))
    await flushPromises()

    expect(createSpy).toHaveBeenCalledTimes(1)
    expect(pushSpy).toHaveBeenCalledWith('/chat')
  })

  it.each([
    ['Ctrl+Shift+O', { ctrlKey: true, shiftKey: true }],
    ['Cmd+Shift+O', { metaKey: true, shiftKey: true }],
  ])('%s creates a new session from inside the composer (#18243)', async (_name, mods) => {
    const commandPaletteRef = ref<{ open: () => void } | null>(null)
    const { useChatStore } = await import('@/stores/useChatStore')
    const TestComp = defineComponent({
      setup() {
        useGlobalShortcuts({ commandPaletteRef })
        return {}
      },
      template: '<textarea />'
    })
    const wrapper = mount(TestComp, { global: { plugins: [router] }, attachTo: document.body })
    await nextTick()

    const createSpy = vi.spyOn(useChatStore(), 'createNewSession')
    const pushSpy = vi.spyOn(router, 'push').mockResolvedValue(undefined)

    // the event comes from a text field: the shortcut is allowed there, unlike Ctrl+N
    wrapper.element.dispatchEvent(makeKeyEvent('O', mods))
    await flushPromises()

    expect(createSpy).toHaveBeenCalledTimes(1)
    expect(pushSpy).toHaveBeenCalledWith('/chat')
    wrapper.unmount()
  })

  it('Ctrl+1 switches to first session and navigates to /chat', async () => {
    const commandPaletteRef = ref<{ open: () => void } | null>(null)

    const { useChatStore } = await import('@/stores/useChatStore')
    const TestComp = defineComponent({
      setup() {
        useGlobalShortcuts({ commandPaletteRef })
        return {}
      },
      template: '<div />'
    })

    mount(TestComp, { global: { plugins: [router] } })
    await nextTick()

    const chatStore = useChatStore()
    // Seed a session
    const sessionId = chatStore.createNewSession('Test session')
    const switchSpy = vi.spyOn(chatStore, 'switchToSession')
    const pushSpy = vi.spyOn(router, 'push').mockResolvedValue(undefined)

    document.dispatchEvent(makeKeyEvent('1', { ctrlKey: true }))
    await flushPromises()

    expect(switchSpy).toHaveBeenCalledWith(sessionId)
    expect(pushSpy).toHaveBeenCalledWith('/chat')
  })

  it('Ctrl+1 does nothing when no sessions exist', async () => {
    const commandPaletteRef = ref<{ open: () => void } | null>(null)

    const { useChatStore } = await import('@/stores/useChatStore')
    const TestComp = defineComponent({
      setup() {
        useGlobalShortcuts({ commandPaletteRef })
        return {}
      },
      template: '<div />'
    })

    mount(TestComp, { global: { plugins: [router] } })
    await nextTick()

    const chatStore = useChatStore()
    const switchSpy = vi.spyOn(chatStore, 'switchToSession')
    const pushSpy = vi.spyOn(router, 'push').mockResolvedValue(undefined)

    // No sessions — shortcut should be a no-op
    document.dispatchEvent(makeKeyEvent('1', { ctrlKey: true }))
    await flushPromises()

    expect(switchSpy).not.toHaveBeenCalled()
    expect(pushSpy).not.toHaveBeenCalled()
  })

  it('Ctrl+9 switches to ninth session when available', async () => {
    const commandPaletteRef = ref<{ open: () => void } | null>(null)

    const { useChatStore } = await import('@/stores/useChatStore')
    const TestComp = defineComponent({
      setup() {
        useGlobalShortcuts({ commandPaletteRef })
        return {}
      },
      template: '<div />'
    })

    mount(TestComp, { global: { plugins: [router] } })
    await nextTick()

    const chatStore = useChatStore()
    const ids: string[] = []
    for (let i = 0; i < 9; i++) {
      ids.push(chatStore.createNewSession(`Session ${i + 1}`))
    }
    // sessions are prepended (unshift), so index 8 = oldest = ids[0]
    const switchSpy = vi.spyOn(chatStore, 'switchToSession')
    const pushSpy = vi.spyOn(router, 'push').mockResolvedValue(undefined)

    document.dispatchEvent(makeKeyEvent('9', { ctrlKey: true }))
    await flushPromises()

    expect(switchSpy).toHaveBeenCalledTimes(1)
    expect(pushSpy).toHaveBeenCalledWith('/chat')
  })

  describe("on a company's CEO page (#24031)", () => {
    const Host = defineComponent({
      setup() {
        useGlobalShortcuts({ commandPaletteRef: ref(null) })
        return {}
      },
      template: '<div />'
    })

    // the CEO page is open with its own chat, and `arrive` says what the way to /chat does
    const onCeoPage = (arrive: () => Promise<void>) => {
      localStorage.clear()
      navigateTo('/llc/companies/c1/ceo-chat')
      const store = useChatStore()
      ;['p1', 'ceo-c1'].forEach((id) => store.importSession({ id, title: id, messages: [], isActive: false } as never))
      store.currentSessionId = 'ceo-c1'
      vi.spyOn(router, 'push').mockImplementation(arrive)
      const wrapper = mount(Host, { global: { plugins: [router] } })
      return { store, wrapper }
    }

    afterEach(() => navigateTo('/'))

    it.each([
      ['New chat', makeKeyEvent('O', { ctrlKey: true, shiftKey: true })],
      ['a numbered chat', makeKeyEvent('1', { ctrlKey: true })],
    ])("%s is saved as the personal chat and leaves the company's alone", async (_name, event) => {
      const { store, wrapper } = onCeoPage(async () => navigateTo('/chat'))
      document.dispatchEvent(event)
      await flushPromises()
      expect(localStorage.getItem(companySessionKey('c1'))).toBe('ceo-c1')
      expect(store.currentSessionId).not.toBe('ceo-c1')
      expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBe(store.currentSessionId)
      wrapper.unmount()
    })

    it('starts no chat when the way to /chat is refused', async () => {
      const refused = Object.assign(new Error('aborted'), { type: 4 }) // NavigationFailureType.aborted
      const { store, wrapper } = onCeoPage((async () => refused) as never)
      document.dispatchEvent(makeKeyEvent('O', { ctrlKey: true, shiftKey: true }))
      await flushPromises()
      expect(store.sessions).toHaveLength(2)
      expect(store.currentSessionId).toBe('ceo-c1')
      wrapper.unmount()
    })
  })
})
