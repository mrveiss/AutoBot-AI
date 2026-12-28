// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23167: CeoChatView switches to the company's own persisted session in setup (before ChatInterface renders),
// restores the personal /chat session on leave, and goes company A -> company B without passing through personal.
import { navigateTo } from '@/test/utils/navigate'
import { HttpError } from '@autobot/ui'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, reactive } from 'vue'
import { config, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { useChatStore } from '@/stores/useChatStore'
import i18n from '@/i18n'
import en from '@/i18n/locales/en.json'
import { PERSONAL_SESSION_KEY, companySessionKey } from '@/stores/chatSurfaceSession'

const h = vi.hoisted(() => ({
  route: { params: { companyId: 'c1' } as Record<string, string> },
  controller: { switchToSession: vi.fn(), createNewSession: vi.fn() },
  seenAtRender: [] as Array<string | null>,
  getMessages: vi.fn(),
}))
vi.mock('vue-router', () => ({ useRoute: () => h.route }))
vi.mock('@/models/repositories', () => ({ chatRepository: { getChatMessages: h.getMessages } }))
vi.mock('@/models/controllers', () => ({ useChatController: () => h.controller }))
vi.mock('@/components/chat/ChatInterface.vue', async () => {
  const { useChatStore: store } = await import('@/stores/useChatStore')
  const { h: element } = await import('vue')
  // as the real send does: with no known open chat, it starts one
  const onClick = () => { if (!store().currentSession) h.controller.createNewSession() }
  return { default: { setup() { h.seenAtRender.push(store().currentSessionId); return () => element('button', { 'data-testid': 'send', onClick }) } } }
})

import ChatInterface from '@/components/chat/ChatInterface.vue'
import CeoChatView from '../CeoChatView.vue'

config.global.plugins = [i18n] // the page says that the chat is being opened, so every mount reads a text

const chat = (id: string) => ({ id, title: id, messages: [], isActive: false })

beforeEach(() => {
  // the app loads its locale lazily (#12342); load English so the title under test is the real text
  i18n.global.setLocaleMessage('en', en as never)
  i18n.global.locale.value = 'en'
  localStorage.clear()
  navigateTo('/llc/companies/c1/ceo-chat')
  setActivePinia(createPinia())
  h.route = reactive({ params: { companyId: 'c1' } })
  h.seenAtRender.length = 0
  h.controller.switchToSession.mockReset().mockImplementation(async (id: string) => { useChatStore().currentSessionId = id })
  h.getMessages.mockReset().mockResolvedValue([])
  h.controller.createNewSession.mockReset().mockImplementation(async () => 'created')
})

function seed(store = useChatStore()) {
  ;['p1', 'ceo-c1', 'ceo-c2'].forEach((id) => store.importSession(chat(id)))
  localStorage.setItem(PERSONAL_SESSION_KEY, 'p1')
  localStorage.setItem(companySessionKey('c1'), 'ceo-c1')
  localStorage.setItem(companySessionKey('c2'), 'ceo-c2')
  return store
}

describe('CeoChatView surface sessions (#23167)', () => {
  it('opens the company session before ChatInterface renders, never the personal one the store held', async () => {
    navigateTo('/chat')
    const store = seed()
    store.currentSessionId = 'p1' // what /chat left in the store
    navigateTo('/llc/companies/c1/ceo-chat')
    mount(CeoChatView)
    await flushPromises()
    expect(h.seenAtRender[0]).toBe('ceo-c1')
    expect(h.controller.switchToSession).toHaveBeenCalledWith('ceo-c1')
  })

  it('restores the personal /chat session on leave', async () => {
    const store = seed()
    const wrapper = mount(CeoChatView)
    await flushPromises()
    navigateTo('/chat')
    wrapper.unmount()
    await flushPromises()
    expect(h.controller.switchToSession).toHaveBeenLastCalledWith('p1')
    expect(store.currentSessionId).toBe('p1')
    expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBe('p1')
    expect(localStorage.getItem(companySessionKey('c1'))).toBe('ceo-c1')
  })

  it('closes the CEO chat synchronously on leave even when the personal chat is missing from the company list', async () => {
    const store = seed()
    store.sessions = store.sessions.filter((c) => c.id !== 'p1') // the company-scoped /llc list lacks the personal chat
    const wrapper = mount(CeoChatView)
    await flushPromises()
    h.controller.switchToSession.mockClear()
    navigateTo('/chat')
    wrapper.unmount()
    expect(store.currentSessionId).toBe('p1') // set before any await
    await flushPromises()
    expect(h.controller.switchToSession).not.toHaveBeenCalled()
    expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBe('p1')
  })

  it('leaves no open chat when there is no personal chat at all', async () => {
    const store = seed()
    localStorage.removeItem(PERSONAL_SESSION_KEY)
    const wrapper = mount(CeoChatView)
    await flushPromises()
    navigateTo('/chat')
    wrapper.unmount()
    expect(store.currentSessionId).toBeNull()
  })

  it('company A to company B enters B directly, without passing through the personal session', async () => {
    seed()
    mount(CeoChatView)
    await flushPromises()
    h.controller.switchToSession.mockClear()
    navigateTo('/llc/companies/c2/ceo-chat')
    h.route.params.companyId = 'c2'
    await nextTick(); await flushPromises()
    expect(h.controller.switchToSession.mock.calls.map((c) => c[0])).toEqual(['ceo-c2'])
    expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBe('p1')
    expect(localStorage.getItem(companySessionKey('c1'))).toBe('ceo-c1')
    expect(localStorage.getItem(companySessionKey('c2'))).toBe('ceo-c2')
  })

  describe('the saved CEO chat is not looked up in the list on screen', () => {
    const withoutRow = () => {
      const store = seed()
      store.sessions = store.sessions.filter((c) => c.id !== 'ceo-c1') // the general list excludes CEO chats
      return store
    }

    it('opens a saved chat the list lacks when the backend still has it, creating nothing', async () => {
      const store = withoutRow()
      mount(CeoChatView)
      await flushPromises()
      expect(h.getMessages).toHaveBeenCalledWith('ceo-c1')
      expect(store.sessions.some((c) => c.id === 'ceo-c1')).toBe(true)
      expect(h.controller.switchToSession).toHaveBeenCalledWith('ceo-c1')
      expect(h.controller.createNewSession).not.toHaveBeenCalled()
      expect(localStorage.getItem(companySessionKey('c1'))).toBe('ceo-c1')
    })

    it.each([403, 404])('creates a replacement only when the backend confirms the saved chat is gone (%s)', async (status) => {
      withoutRow()
      // the real error shape: ChatRepository._request throws HttpError, which carries .status
      h.getMessages.mockRejectedValue(new HttpError(status, 'gone'))
      mount(CeoChatView)
      await flushPromises()
      expect(h.controller.createNewSession).toHaveBeenCalledTimes(1)
      expect(h.controller.createNewSession.mock.calls[0][0]).toBe('CEO · c1') // i18n llc.ceoChat.sessionTitle
    })

    it('never opens a chat that belongs to another company (#24031)', async () => {
      const store = seed()
      store.importSession({ ...chat('ceo-c1'), companyId: 'c2' }) // the server says so
      mount(CeoChatView)
      await flushPromises()
      expect(h.controller.switchToSession).not.toHaveBeenCalledWith('ceo-c1')
      expect(h.controller.createNewSession).toHaveBeenCalledTimes(1)
      expect(store.sessions.find((c) => c.id === 'ceo-c1')?.companyId).toBe('c2')
    })

    it('lets go of a chat this browser still holds when the server says it is gone (#24031)', async () => {
      const store = withoutRow()
      store.importSession({ ...chat('ceo-c1'), unlisted: true })
      h.getMessages.mockRejectedValue(new HttpError(404, 'gone'))
      mount(CeoChatView)
      await flushPromises()
      expect(store.sessions.some((c) => c.id === 'ceo-c1')).toBe(false)
      expect(h.controller.createNewSession).toHaveBeenCalledTimes(1)
    })

    it('never creates a replacement over a saved chat when the lookup merely failed', async () => {
      withoutRow()
      h.getMessages.mockRejectedValueOnce(new Error('network down'))
      const wrapper = mount(CeoChatView)
      await flushPromises()
      expect(h.controller.createNewSession).not.toHaveBeenCalled()
      expect(localStorage.getItem(companySessionKey('c1'))).toBe('ceo-c1')
      // No chat to type into: the first message would have started a chat outside the company (#23996).
      expect(wrapper.text()).toContain(en.llc.ceoChat.openFailed)
      expect(wrapper.findComponent(ChatInterface).exists()).toBe(false)

      await wrapper.get('[data-testid="ceo-chat-open-failed"] button').trigger('click')
      await flushPromises()
      expect(h.controller.switchToSession).toHaveBeenCalledWith('ceo-c1')
      expect(wrapper.findComponent(ChatInterface).exists()).toBe(true)
      expect(wrapper.text()).not.toContain(en.llc.ceoChat.openFailed)
    })
  })

  describe('while the chat is being opened or created (#24024)', () => {
    const shown = (wrapper: ReturnType<typeof mount>) => ({
      chat: wrapper.findComponent(ChatInterface).exists(),
      opening: wrapper.text().includes(en.llc.ceoChat.opening),
    })
    const trySend = async (wrapper: ReturnType<typeof mount>) => {
      const send = wrapper.find('[data-testid="send"]')
      if (send.exists()) await send.trigger('click')
    }

    it('has no message box during a pending lookup: nothing is created and the saved id stays', async () => {
      const store = seed()
      store.sessions = store.sessions.filter((c) => c.id !== 'ceo-c1')
      let release: (v: unknown[]) => void = () => {}
      h.getMessages.mockReturnValue(new Promise((resolve) => { release = resolve }))
      const wrapper = mount(CeoChatView)
      await flushPromises()
      await trySend(wrapper)
      expect(shown(wrapper)).toEqual({ chat: false, opening: true })
      expect(h.controller.createNewSession).not.toHaveBeenCalled()
      expect(localStorage.getItem(companySessionKey('c1'))).toBe('ceo-c1')

      release([])
      await flushPromises()
      expect(shown(wrapper)).toEqual({ chat: true, opening: false })
      await trySend(wrapper)
      expect(store.currentSession?.id).toBe('ceo-c1') // the message goes to the company's chat
      expect(h.controller.createNewSession).not.toHaveBeenCalled()
    })

    it('has no message box while the first chat of the company is being created', async () => {
      let created: (id: string) => void = () => {}
      const store = useChatStore()
      h.controller.createNewSession.mockReturnValue(new Promise<string>((resolve) => {
        created = (id) => { store.importSession(chat(id)); store.currentSessionId = id; resolve(id) } // as the real one
      }))
      const wrapper = mount(CeoChatView)
      await flushPromises()
      expect(shown(wrapper)).toEqual({ chat: false, opening: true })

      created('new-c1')
      await flushPromises()
      expect(shown(wrapper)).toEqual({ chat: true, opening: false })
      await trySend(wrapper)
      expect(store.currentSession?.id).toBe('new-c1')
      expect(h.controller.createNewSession).toHaveBeenCalledTimes(1) // the message starts no second chat
    })

    it('shows a listed chat at once, before its messages are loaded', async () => {
      seed()
      h.controller.switchToSession.mockReturnValue(new Promise(() => {}))
      const wrapper = mount(CeoChatView)
      await nextTick()
      expect(shown(wrapper)).toEqual({ chat: true, opening: false })
    })
  })

  it('marks the open chat as one of its company that no list holds, whether it was known here or not (#24031)', async () => {
    const store = seed()
    store.sessions = store.sessions.filter((c) => c.id !== 'ceo-c2')
    mount(CeoChatView)
    await flushPromises()
    navigateTo('/llc/companies/c2/ceo-chat')
    h.route.params.companyId = 'c2'
    await nextTick(); await flushPromises()
    const marks = (id: string) => { const s = store.sessions.find((c) => c.id === id); return [s?.companyId, s?.unlisted] }
    expect([marks('ceo-c1'), marks('ceo-c2'), marks('p1')]).toEqual([['c1', true], ['c2', true], [undefined, undefined]])
  })

  describe('an enter that resolves after the visit ended applies nothing', () => {
    const lateLookup = () => {
      let release: (v: unknown[]) => void = () => {}
      h.getMessages.mockReturnValue(new Promise((resolve) => { release = resolve }))
      return () => release([])
    }

    it('company A to B: the late lookup of A never switches to A, and B keeps its own key', async () => {
      const store = seed()
      store.sessions = store.sessions.filter((c) => c.id !== 'ceo-c1')
      const resolveA = lateLookup() // A's lookup is in flight
      mount(CeoChatView)
      await flushPromises()
      h.getMessages.mockResolvedValue([])
      navigateTo('/llc/companies/c2/ceo-chat')
      h.route.params.companyId = 'c2'
      await nextTick(); await flushPromises()
      h.controller.switchToSession.mockClear()
      resolveA() // A resolves late
      await flushPromises()
      expect(h.controller.switchToSession).not.toHaveBeenCalledWith('ceo-c1')
      expect(localStorage.getItem(companySessionKey('c2'))).toBe('ceo-c2')
      expect(localStorage.getItem(companySessionKey('c1'))).toBe('ceo-c1')
    })

    it('a late refusal does not take the chat away from a newer visit that has it open', async () => {
      const store = seed()
      store.sessions = store.sessions.filter((c) => c.id !== 'ceo-c1')
      let refuse: (e: unknown) => void = () => {}
      h.getMessages.mockReturnValueOnce(new Promise((_, reject) => { refuse = reject }))
      const first = mount(CeoChatView)
      await flushPromises()
      navigateTo('/chat')
      first.unmount()
      await flushPromises()
      navigateTo('/llc/companies/c1/ceo-chat')
      mount(CeoChatView) // its own lookup succeeds
      await flushPromises()
      refuse(new HttpError(403, 'refused'))
      await flushPromises()
      expect(store.currentSession?.id).toBe('ceo-c1')
      expect(h.controller.createNewSession).not.toHaveBeenCalled()
    })

    it('leaving to /chat mid-flight: the late lookup does not open the CEO chat on /chat or in the personal key', async () => {
      const store = seed()
      store.sessions = store.sessions.filter((c) => c.id !== 'ceo-c1')
      const resolve = lateLookup()
      const wrapper = mount(CeoChatView)
      await flushPromises()
      navigateTo('/chat')
      wrapper.unmount()
      await flushPromises()
      resolve()
      await flushPromises()
      expect(h.controller.switchToSession).not.toHaveBeenCalledWith('ceo-c1')
      expect(store.currentSessionId).toBe('p1')
      expect(localStorage.getItem(PERSONAL_SESSION_KEY)).toBe('p1')
      expect(h.controller.createNewSession).not.toHaveBeenCalled()
    })
  })

  describe('a same-company round trip with the first create still in flight (#23189)', () => {
    it('hands the create a visit predicate that is false once the company was left and re-entered', async () => {
      const store = seed()
      store.sessions = store.sessions.filter((c) => c.id !== 'ceo-c1')
      h.getMessages.mockRejectedValue(new HttpError(404, 'gone')) // c1 has no saved chat: each visit creates one
      mount(CeoChatView)
      await flushPromises()
      navigateTo('/llc/companies/c2/ceo-chat')
      h.route.params.companyId = 'c2'
      await nextTick(); await flushPromises()
      navigateTo('/llc/companies/c1/ceo-chat')
      h.route.params.companyId = 'c1'
      await nextTick(); await flushPromises()
      const c1Calls = h.controller.createNewSession.mock.calls.filter((c) => c[0] === 'CEO · c1')
      expect(c1Calls).toHaveLength(2)
      expect(c1Calls[0][2]()).toBe(false) // the first visit's create is superseded
      expect(c1Calls[1][2]()).toBe(true)
    })

    it('a re-entry after the view unmounted (via /chat) still supersedes the first create', async () => {
      const store = seed()
      store.sessions = store.sessions.filter((c) => c.id !== 'ceo-c1')
      h.getMessages.mockRejectedValue(new HttpError(404, 'gone'))
      const first = mount(CeoChatView)
      await flushPromises()
      navigateTo('/chat')
      first.unmount()
      await flushPromises()
      navigateTo('/llc/companies/c1/ceo-chat')
      mount(CeoChatView)
      await flushPromises()
      const c1Calls = h.controller.createNewSession.mock.calls.filter((c) => c[0] === 'CEO · c1')
      expect(c1Calls).toHaveLength(2)
      expect(c1Calls[0][2]()).toBe(false)
      expect(c1Calls[1][2]()).toBe(true)
    })

    it('a one-way departure to /chat does not supersede the create: the late chat stays the saved one', async () => {
      const store = seed()
      store.sessions = store.sessions.filter((c) => c.id !== 'ceo-c1')
      h.getMessages.mockRejectedValue(new HttpError(404, 'gone'))
      const wrapper = mount(CeoChatView)
      await flushPromises()
      navigateTo('/chat')
      wrapper.unmount()
      await flushPromises()
      expect(h.controller.createNewSession.mock.calls[0][2]()).toBe(true)
    })
  })
})
