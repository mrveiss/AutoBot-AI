// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * CaptchaNotification (#23455): the pending-CAPTCHA restore runs on sign-in, never before it.
 * A signed-out mount makes no authenticated call and shows no restore-failed banner; a CAPTCHA
 * that was already pending when the user signs in is shown after sign-in.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import en from '@/i18n/locales/en.json'
import CaptchaNotification from '../CaptchaNotification.vue'
import apiClient from '@/utils/ApiClient'
import { useUserStore } from '@/stores/useUserStore'
import { HttpError } from '@autobot/ui'

vi.mock('@/utils/ApiClient', () => ({
  default: { get: vi.fn(), post: vi.fn(), call: vi.fn() },
}))
vi.mock('@/composables/useEventBus', () => ({
  useEventBus: () => ({ subscribe: vi.fn(() => vi.fn()) }),
}))
vi.mock('@/config/ssot-config', () => ({
  getServiceUrl: () => undefined,
  getApiBase: () => '/api',
}))

const call = apiClient.call as unknown as ReturnType<typeof vi.fn>
const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const BANNER = '[data-testid="captcha-restore-failed"]'

const pendingReply = () => ({
  data: {
    timestamp: new Date().toISOString(),
    pending_captchas: {
      waiting: {
        status: 'pending',
        url: 'https://example.test/waiting',
        captcha_type: 'recaptcha',
        timeout_seconds: 120,
        expires_at: new Date(Date.now() + 90_000).toISOString(),
      },
    },
  },
})
const unauthorized = () => new HttpError(401, 'Unauthorized')  // the kit's class: the guard is isHttpError (instanceof)

function mountSignedOut() {
  const wrapper = mount(CaptchaNotification, { attachTo: document.body, global: { plugins: [i18n] } })
  return { wrapper, user: useUserStore() }
}
const signIn = (user: ReturnType<typeof useUserStore>) =>
  user.login({ id: '1', username: 'jane' } as never, { token: 't' })
const banner = () => document.body.querySelector(BANNER)

beforeEach(() => {
  document.body.innerHTML = ''
  localStorage.clear()
  setActivePinia(createPinia())
  call.mockReset()
})

describe('CaptchaNotification restore (#23455)', () => {
  it('(a) shows no restore-failed banner signed out or after sign-in', async () => {
    call.mockResolvedValue({ data: { pending_captchas: {} } })
    const { wrapper, user } = mountSignedOut()
    await flushPromises()
    expect(banner()).toBeNull()
    signIn(user)
    await flushPromises()
    expect(banner()).toBeNull()
    wrapper.unmount()
  })

  it('(a) a 401 is not shown as a failed restore', async () => {
    call.mockRejectedValue(unauthorized())
    const { wrapper, user } = mountSignedOut()
    await flushPromises()
    signIn(user)
    await flushPromises()
    expect(banner()).toBeNull()
    wrapper.unmount()
  })

  it('(b) shows a CAPTCHA that was pending at sign-in', async () => {
    call.mockResolvedValue(pendingReply())
    const { wrapper, user } = mountSignedOut()
    await flushPromises()
    expect(document.body.textContent).not.toContain('https://example.test/waiting')
    signIn(user)
    await flushPromises()
    expect(document.body.textContent).toContain(en.research.captcha.detected)
    wrapper.unmount()
  })

  it('(c) does not call /api/captcha/pending while signed out, then exactly once after sign-in', async () => {
    call.mockResolvedValue({ data: { pending_captchas: {} } })
    const { wrapper, user } = mountSignedOut()
    await flushPromises()
    expect(call).not.toHaveBeenCalled()
    signIn(user)
    await flushPromises()
    expect(call).toHaveBeenCalledExactlyOnceWith('get', '/api/captcha/pending', { signal: expect.any(AbortSignal) })
    wrapper.unmount()
  })
})
