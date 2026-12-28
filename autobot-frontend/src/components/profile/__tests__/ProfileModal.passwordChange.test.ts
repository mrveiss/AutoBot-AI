// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23803: after a password change the login page opens with the reason; a failure shows translated text.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import en from '@/i18n/locales/en.json'

const fetchWithAuth = vi.hoisted(() => vi.fn())
const push = vi.hoisted(() => vi.fn())
const showToast = vi.hoisted(() => vi.fn())
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import ProfileModal from '../ProfileModal.vue'
import { ApiClient } from '@/utils/ApiClient'
import { resetCircuitBreakers } from '@/utils/apiCircuitBreaker'
import { isSessionRedirectHeld } from '@/utils/rejectedSession'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })

/** A request of another part of the page, sent with the old token and answered 401. */
async function background401(): Promise<string> {
  localStorage.setItem('autobot_auth', JSON.stringify({ token: 'live-jwt' }))
  await new ApiClient().rawRequest('/nodes')
  await vi.dynamicImportSettled()
  return window.location.href
}

async function submit(...responses: (Response | Error)[]) {
  setActivePinia(createPinia())
  for (const response of responses) {
    if (response instanceof Error) fetchWithAuth.mockRejectedValueOnce(response)
    else fetchWithAuth.mockResolvedValueOnce(response)
  }
  return mountAndSubmit()
}

async function mountAndSubmit() {
  const wrapper = mount(ProfileModal, {
    props: { isOpen: true },
    global: {
      // A failed navigation reaches Vue's handler; it is the subject of one test, not an error of it.
      config: { errorHandler: () => {} },
      plugins: [i18n],
      stubs: {
        BaseModal: { template: '<div><slot /></div>' },
        VoiceSettingsPanel: true,
        LanguageSettingsPanel: true,
        DeviceManagementPanel: true,
      },
    },
  })
  await wrapper.findAll('[role="tab"]').find((tab) => tab.text() === en.profile.tabSecurity)!.trigger('click')
  const inputs = wrapper.findAll('input[type="password"]')
  for (const [index, value] of ['old', 'New12345', 'New12345'].entries()) await inputs[index].setValue(value)
  await wrapper.findAll('button').find((b) => b.text() === en.profile.changePassword)!.trigger('click')
  await flushPromises()
  return wrapper
}

const reply = (status: number, body: unknown = {}) => new Response(JSON.stringify(body), { status })
const originalLocation = window.location

beforeEach(() => {
  fetchWithAuth.mockReset()
  push.mockReset()
  showToast.mockReset()
  localStorage.clear()
  resetCircuitBreakers()
  Object.defineProperty(window, 'location', { configurable: true, value: { pathname: '/settings', href: '' } })
  vi.stubGlobal('fetch', vi.fn(async () => reply(401)))
})

afterEach(() => {
  vi.unstubAllGlobals()
  Object.defineProperty(window, 'location', { configurable: true, value: originalLocation })
})

describe('ProfileModal password change (#23803)', () => {
  it('closes, opens the login page and says to sign in with the new password', async () => {
    const wrapper = await submit(new Response(JSON.stringify({ success: true }), { status: 200 }))
    expect(push).toHaveBeenCalledWith({ name: 'login' })
    expect(showToast).toHaveBeenCalledWith(en.profile.pwSignInAgain, 'success', 0)
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('stays, with readable text, when the server sends no sentence', async () => {
    const wrapper = await submit(new Response(JSON.stringify({ detail: { code: 'weak' } }), { status: 400 }))
    expect(wrapper.text()).toContain(en.profile.pwChangeFailed)
    expect(wrapper.text()).not.toContain('[object Object]')
    expect(push).not.toHaveBeenCalled()
  })

  it('signed out by a failure still opens the login page, with a translated reason if the server gave none', async () => {
    await submit(reply(503), reply(401))
    expect(push).toHaveBeenCalledWith({ name: 'login' })
    expect(showToast).toHaveBeenCalledWith(en.profile.pwChangeFailed, 'warning', 0)
  })

  it('says it is a network error when the request never arrived', async () => {
    const wrapper = await submit(new TypeError('offline'))
    expect(wrapper.text()).toContain(en.profile.pwNetworkError)
    expect(isSessionRedirectHeld()).toBe(false)
  })

  it('a background 401 during the change, or before the login page is there, does not reload the page', async () => {
    setActivePinia(createPinia())
    const seen: string[] = []
    fetchWithAuth.mockImplementation(async () => {
      seen.push(await background401())
      return reply(200, { success: true })
    })
    push.mockImplementation(async () => {
      seen.push(await background401())
    })
    await mountAndSubmit()
    expect(seen).toEqual(['', ''])
    expect(isSessionRedirectHeld()).toBe(false)
    expect(await background401()).toBe('/login?redirect=%2Fsettings')
  })

  it('releases the hold after a failed change', async () => {
    await submit(reply(400, { detail: 'no' }))
    expect(await background401()).toBe('/login?redirect=%2Fsettings')
  })

  it('releases the hold when the move to the login page fails', async () => {
    push.mockRejectedValue(new Error('chunk'))
    await submit(reply(200, { success: true }))
    expect(isSessionRedirectHeld()).toBe(false)
  })
})
