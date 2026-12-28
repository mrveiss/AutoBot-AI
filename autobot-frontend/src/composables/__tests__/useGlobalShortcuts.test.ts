// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest'
import { defineComponent, ref, nextTick } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import { useGlobalShortcuts } from '../useGlobalShortcuts'
import { useChatStore } from '@/stores/useChatStore'
import { companySessionKey, PERSONAL_SESSION_KEY } from '@/stores/chatSurfaceSession'
import { navigateTo } from '@/test/utils/navigate'

const h = vi.hoisted(() => ({ createNewSession: vi.fn(), switchToSession: vi.fn() }))
vi.mock('@/models/controllers', () => ({ useChatController: () => h }))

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
    h.createNewSession.mockImplementation(async () => useChatStore().createNewSession())
    h.switchToSession.mockReset().mockImplementation(async (id: string) => useChatStore().switchToSession(id))
    router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/chat', component: { template: '<div />' } },
        { path: '/llc/companies/:companyId/ceo-chat', component: { template: '<div />' } }
      ]
    })
    router.afterEach((to) => navigateTo(to.path)) // the surface rule reads the page's address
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
    const pushSpy = vi.spyOn(router, 'push')

    document.dispatchEvent(makeKeyEvent('n', { ctrlKey: true }))
    await flushPromises()

    await vi.waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1))
    expect(h.createNewSession).toHaveBeenCalledTimes(1) // the controller's, which the server knows too (#24031)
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
    const pushSpy = vi.spyOn(router, 'push')

    // the event comes from a text field: the shortcut is allowed there, unlike Ctrl+N
    wrapper.element.dispatchEvent(makeKeyEvent('O', mods))
    await flushPromises()

    await vi.waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1))
    expect(h.createNewSession).toHaveBeenCalledTimes(1) // the controller's, which the server knows too (#24031)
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
    const pushSpy = vi.spyOn(router, 'push')

    document.dispatchEvent(makeKeyEvent('1', { ctrlKey: true }))
    await flushPromises()

    await vi.waitFor(() => expect(switchSpy).toHaveBeenCalledWith(sessionId))
    expect(h.switchToSession).toHaveBeenCalledWith(sessionId) // the controller's, which loads the messages (#24051)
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
    const pushSpy = vi.spyOn(router, 'push')

    // No sessions — shortcut should be a no-op
    document.dispatchEvent(makeKeyEvent('1', { ctrlKey: true }))
    await flushPromises()

    expect(switchSpy).not.toHaveBeenCalled()
    expect(h.switchToSession).not.toHaveBeenCalled()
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
    const pushSpy = vi.spyOn(router, 'push')

    document.dispatchEvent(makeKeyEvent('9', { ctrlKey: true }))
    await flushPromises()

    await vi.waitFor(() => expect(switchSpy).toHaveBeenCalledTimes(1))
    expect(h.switchToSession).toHaveBeenCalledWith(ids[0])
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

    const onCeoPage = async () => {
      localStorage.clear()
      await router.push('/llc/companies/c1/ceo-chat')
      const store = useChatStore()
      const row = (id: string) => ({ id, title: id, messages: [], isActive: false })
      store.importSession({ ...row('ceo-c1'), unlisted: true })
      store.importSession(row('p1'))
      store.currentSessionId = 'ceo-c1'
      mount(Host, { global: { plugins: [router] } })
      return store
    }

    afterEach(() => navigateTo('/'))

    it('New chat is saved as the personal chat and leaves the company\'s alone', async () => {
      const store = await onCeoPage()
      document.dispatchEvent(makeKeyEvent('O', { ctrlKey: true, shiftKey: true }))
      await flushPromises()
      await vi.waitFor(() => expect(store.sessions).toHaveLength(3))
      expect(localStorage.getItem(companySessionKey('c1'))).toBe('ceo-c1')
      expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBe(store.currentSessionId)
      expect(['ceo-c1', 'p1']).not.toContain(store.currentSessionId)
    })

    it("Ctrl+1 opens the first chat that /chat can show, not the company's", async () => {
      const store = await onCeoPage()
      document.dispatchEvent(makeKeyEvent('1', { ctrlKey: true }))
      await flushPromises()
      await vi.waitFor(() => expect(store.currentSessionId).toBe('p1'))
      expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBe('p1')
      expect(localStorage.getItem(companySessionKey('c1'))).toBe('ceo-c1')
    })

    it('Ctrl+1 skips a listed chat that belongs to a company', async () => {
      const store = await onCeoPage()
      const tagged = { id: 'c1-chat', title: 'c1-chat', messages: [], isActive: false, companyId: 'c1' }
      store.sessions = [tagged as (typeof store.sessions)[number], ...store.sessions]
      document.dispatchEvent(makeKeyEvent('1', { ctrlKey: true }))
      await flushPromises()
      await vi.waitFor(() => expect(store.currentSessionId).toBe('p1'))
      expect(h.switchToSession).not.toHaveBeenCalledWith('c1-chat')
    })

    it('starts no chat when the page may not be left', async () => {
      const store = await onCeoPage()
      router.beforeEach(() => false)
      document.dispatchEvent(makeKeyEvent('O', { ctrlKey: true, shiftKey: true }))
      await flushPromises()
      expect(h.createNewSession).not.toHaveBeenCalled()
      expect(store.sessions).toHaveLength(2)
      expect(store.currentSessionId).toBe('ceo-c1')
    })
  })

  it('starts a new chat also when /chat is open already', async () => {
    await router.push('/chat')
    const store = useChatStore()
    const Host = defineComponent({
      setup() {
        useGlobalShortcuts({ commandPaletteRef: ref(null) })
        return {}
      },
      template: '<div />'
    })
    mount(Host, { global: { plugins: [router] } })
    document.dispatchEvent(makeKeyEvent('O', { ctrlKey: true, shiftKey: true }))
    await flushPromises()
    await vi.waitFor(() => expect(store.sessions).toHaveLength(1))
  })
})
