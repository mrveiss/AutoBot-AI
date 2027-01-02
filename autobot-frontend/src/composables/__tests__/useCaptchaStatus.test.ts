// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * `openVnc` resolves its URL from SSOT and refuses when there is none (#17423).
 *
 * The function used to prefer a field on the CAPTCHA payload and fall back to a
 * URL it assembled inline from two VITE_* variables with hardcoded defaults --
 * a browser-LOCAL address, correct only where the browser runs beside the user.
 * It failed silently: `window.open` succeeds on a URL pointing at nothing.
 *
 * Both assertions below would pass against the old code for the wrong reason if
 * they only checked "a window opened", so each pins WHICH url and whether a
 * window opened at all.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { effectScope, nextTick } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { readFileSync, readdirSync } from 'node:fs'
import { resolve } from 'node:path'

// `vi.hoisted`, not a plain `const`: vitest hoists every `vi.mock` call and the
// module imports above these declarations, and `useCaptchaStatus` calls
// `createLogger` at MODULE scope -- so the mock factory runs during import and a
// plain const is still uninitialised ("Cannot access 'mockLoggerError' before
// initialization"). Hoisting the spies with the mocks is the fix.
const { mockGetServiceUrl, mockLoggerError, mockSubscribe } = vi.hoisted(() => ({
  mockGetServiceUrl: vi.fn(),
  mockLoggerError: vi.fn(),
  mockSubscribe: vi.fn(() => vi.fn()),
}))

vi.mock('@/config/ssot-config', () => ({
  getServiceUrl: (name: string) => mockGetServiceUrl(name),
  getApiBase: () => 'http://backend.test',
}))

vi.mock('@/utils/ApiClient', () => ({
  default: { get: vi.fn(), post: vi.fn(), call: vi.fn() },
}))

vi.mock('@/composables/useEventBus', () => ({
  // `subscribe` is the whole API this composable uses (line 96); a mock shaped
  // like `on`/`off` destructures to undefined and fails with
  // "subscribe is not a function" before any assertion runs.
  useEventBus: () => ({ subscribe: mockSubscribe }),
}))

vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({
    error: mockLoggerError,
    warn: vi.fn(),
    info: vi.fn(),
    debug: vi.fn(),
  }),
}))

import { captchaTypeLabelKeyFor, useCaptchaStatus } from '../research/useCaptchaStatus'
import apiClient from '@/utils/ApiClient'
import { useUserStore } from '@/stores/useUserStore'
import { HttpError } from '@autobot/ui'

// The composable reads the user store, so every case runs under a fresh pinia.
beforeEach(() => {
  setActivePinia(createPinia())
})

/** Run the composable inside a scope, as its siblings' specs do -- it registers
 *  an `onUnmounted` hook and would warn outside one. */
function withCaptchaStatus<T>(fn: (api: ReturnType<typeof useCaptchaStatus>) => T): T {
  const scope = effectScope()
  let pending = false
  try {
    const result = scope.run(() => fn(useCaptchaStatus()))!
    // An async body must finish before the scope is disposed: a disposed composable ignores late replies.
    if (result instanceof Promise) {
      pending = true
      return result.finally(() => scope.stop()) as T
    }
    return result
  } finally {
    if (!pending) scope.stop()
  }
}

describe('openVnc', () => {
  let openSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    mockGetServiceUrl.mockReset()
    mockLoggerError.mockReset()
    openSpy = vi.spyOn(window, 'open').mockImplementation(() => null)
  })

  it('opens exactly the URL SSOT returns', () => {
    mockGetServiceUrl.mockReturnValue('https://browser-host.internal:6080/vnc.html')

    withCaptchaStatus((api) => api.openVnc())

    expect(mockGetServiceUrl).toHaveBeenCalledWith('vnc')
    expect(openSpy).toHaveBeenCalledWith(
      'https://browser-host.internal:6080/vnc.html',
      '_blank',
      'noopener,noreferrer',
    )
  })

  it('does not assemble a URL of its own', () => {
    // The regression this file exists for: a host SSOT never mentioned means
    // the function built the address itself.
    mockGetServiceUrl.mockReturnValue('https://browser-host.internal:6080/vnc.html')

    withCaptchaStatus((api) => api.openVnc())

    const opened = String(openSpy.mock.calls[0]?.[0] ?? '')
    expect(opened).toBe('https://browser-host.internal:6080/vnc.html')
    expect(opened).not.toContain('localhost')
  })

  it('opens no window and logs an error when no VNC URL is configured', () => {
    mockGetServiceUrl.mockReturnValue(undefined)

    withCaptchaStatus((api) => api.openVnc())

    expect(openSpy).not.toHaveBeenCalled()
    expect(mockLoggerError).toHaveBeenCalledOnce()
  })

  it('opens no window for an empty string either', () => {
    // `getServiceUrl` returns `string | undefined`; an empty string is the
    // shape a misconfigured accessor produces, and `window.open('')` opens a
    // blank tab rather than failing.
    mockGetServiceUrl.mockReturnValue('')

    withCaptchaStatus((api) => api.openVnc())

    expect(openSpy).not.toHaveBeenCalled()
  })
})

describe('captchaTypeLabelKeyFor', () => {
  const en = JSON.parse(readFileSync(resolve(__dirname, '../../i18n/locales/en.json'), 'utf-8'))
  const localeFiles = readdirSync(resolve(__dirname, '../../i18n/locales')).filter((f) => f.endsWith('.json'))

  it.each([
    ['recaptcha', 'recaptcha'],
    ['hcaptcha', 'hcaptcha'],
    ['cloudflare', 'cloudflare'],
    ['slider', 'slider'],
    ['image_select', 'imageSelect'],
    ['text', 'text'],
    ['text_image', 'text'],
    ['math', 'math'],
    ['unknown', 'unknown'],
  ])('maps %s to its own label', (wire, slug) => {
    expect(captchaTypeLabelKeyFor(wire)).toBe(`research.captcha.types.${slug}`)
  })

  it.each([undefined, '', 'nonsense'])('shows the unknown label for %s', (wire) => {
    expect(captchaTypeLabelKeyFor(wire)).toBe('research.captcha.types.unknown')
  })

  // Contract (#22746): a locale omits a label identical to English; it renders through fallbackLocale 'en'.
  it('every key it can return resolves in all 11 locales, through English when a locale omits it', () => {
    expect(localeFiles).toHaveLength(11)
    const keys = new Set(
      ['recaptcha', 'hcaptcha', 'cloudflare', 'slider', 'image_select', 'text', 'math', 'unknown', 'x'].map(
        captchaTypeLabelKeyFor,
      ),
    )
    for (const file of localeFiles) {
      const path = resolve(__dirname, '../../i18n/locales', file)
      const own = JSON.parse(readFileSync(path, 'utf-8')).research.captcha.types
      const types = { ...en.research.captcha.types, ...own }
      for (const key of keys) expect(types[key.split('.').pop()!], `${file}: ${key}`).toBeTruthy()
      if (file === 'en.json') continue
      for (const [slug, text] of Object.entries(own)) {
        expect(text, `${file}: ${slug} is an English copy`).not.toBe(en.research.captcha.types[slug])
      }
    }
    expect(Object.keys(en.research.captcha.types)).toHaveLength(8)
  })
})

/**
 * The declared `DataResponse[CaptchaPendingData]` body, with `expires_at` `secondsLeft` after the server's own
 * `timestamp`; the server clock runs `serverSkewMs` away from the workstation clock (#22232).
 */
function pendingReply(entries: Record<string, { status: string; secondsLeft?: number }>, serverSkewMs = 0) {
  const serverNow = Date.now() + serverSkewMs
  const pending_captchas = Object.fromEntries(
    Object.entries(entries).map(([id, { status, secondsLeft = 90 }]) => [
      id,
      {
        status,
        url: `https://example.test/${id}`,
        captcha_type: 'recaptcha',
        timeout_seconds: 120,
        expires_at: new Date(serverNow + secondsLeft * 1000).toISOString(),
      },
    ]),
  )
  return {
    success: true,
    data: {
      success: true,
      count: Object.keys(pending_captchas).length,
      timestamp: new Date(serverNow).toISOString(),
      pending_captchas,
    },
  }
}

describe('loadPendingCaptchas (#22215)', () => {
  const get = apiClient.call as unknown as ReturnType<typeof vi.fn>

  beforeEach(() => {
    get.mockReset()
    mockLoggerError.mockReset()
  })

  it('calls GET /captcha/pending and shows the first still-pending CAPTCHA', async () => {
    get.mockResolvedValue(pendingReply({ done: { status: 'solved' }, waiting: { status: 'pending' } }))

    const shown = await withCaptchaStatus(async (api) => {
      await api.loadPendingCaptchas()
      return api.activeCaptcha.value
    })

    expect(get).toHaveBeenCalledExactlyOnceWith('get', '/api/captcha/pending', { signal: expect.any(AbortSignal) })
    expect(shown?.captcha_id).toBe('waiting')
    expect(shown?.timeout_seconds).toBe(120)
  })

  it('restores the URL, type and remaining time from the entry', async () => {
    get.mockResolvedValue(pendingReply({ w: { status: 'pending', secondsLeft: 45 } }))

    const state = await withCaptchaStatus(async (api) => {
      await api.loadPendingCaptchas()
      return { shown: api.activeCaptcha.value, left: api.timeRemaining.value }
    })

    expect(state.shown?.url).toBe('https://example.test/w')
    expect(state.shown?.captcha_type).toBe('recaptcha')
    expect(state.left).toBeGreaterThan(40)
    expect(state.left).toBeLessThanOrEqual(45)
  })

  it.each([-120_000, 120_000])('restores the server-derived time under a %i ms clock skew', async (skew) => {
    get.mockResolvedValue(pendingReply({ w: { status: 'pending', secondsLeft: 45 } }, skew))

    const left = await withCaptchaStatus(async (api) => {
      await api.loadPendingCaptchas()
      return api.timeRemaining.value
    })

    expect(left).toBe(45)
  })

  it('counts from the server stamp: only time before it is covered, no local round trip is deducted', async () => {
    get.mockResolvedValue(pendingReply({ w: { status: 'pending', secondsLeft: 2 } }))

    const left = await withCaptchaStatus(async (api) => {
      await api.loadPendingCaptchas()
      return api.timeRemaining.value
    })

    expect(left).toBe(2)
  })

  it('does not restore a CAPTCHA whose expiry has passed', async () => {
    get.mockResolvedValue(pendingReply({ late: { status: 'pending', secondsLeft: -5 } }))

    const shown = await withCaptchaStatus(async (api) => {
      await api.loadPendingCaptchas()
      return api.activeCaptcha.value
    })

    expect(shown).toBeNull()
  })

  it('reads only the declared envelope: a flat body shows nothing', async () => {
    get.mockResolvedValue({ success: true, count: 1, timestamp: 't0', pending_captchas: { w: { status: 'pending' } } })

    const shown = await withCaptchaStatus(async (api) => {
      await api.loadPendingCaptchas()
      return api.activeCaptcha.value
    })

    expect(shown).toBeNull()
  })

  it('shows nothing when none is pending', async () => {
    get.mockResolvedValue(pendingReply({}))

    const shown = await withCaptchaStatus(async (api) => {
      await api.loadPendingCaptchas()
      return api.activeCaptcha.value
    })

    expect(shown).toBeNull()
  })

  it('logs and shows nothing when the route fails', async () => {
    get.mockRejectedValue(new Error('500'))

    const shown = await withCaptchaStatus(async (api) => {
      await api.loadPendingCaptchas()
      return api.activeCaptcha.value
    })

    expect(shown).toBeNull()
    expect(mockLoggerError).toHaveBeenCalledOnce()
  })

  it('flags a failed restore apart from an empty one, and clears the flag on retry', async () => {
    get.mockRejectedValueOnce(new Error('500'))
    get.mockResolvedValueOnce(pendingReply({}))

    const flags = await withCaptchaStatus(async (api) => {
      await api.loadPendingCaptchas()
      const afterFailure = api.pendingLoadFailed.value
      await api.loadPendingCaptchas()
      return { afterFailure, afterEmpty: api.pendingLoadFailed.value }
    })

    expect(flags).toEqual({ afterFailure: true, afterEmpty: false })
  })

  it('does not restore a CAPTCHA whose terminal event arrived first', async () => {
    let reply!: (v: unknown) => void
    get.mockImplementation(() => new Promise((r) => (reply = r)))

    const shown = await withCaptchaStatus(async (api) => {
      const loading = api.loadPendingCaptchas()
      const handler = (mockSubscribe.mock.calls.at(-1) as unknown as [string, (e: unknown) => void])[1]
      handler({ event_type: 'captcha_resolved', payload: { captcha_id: 'gone' } })
      reply(pendingReply({ gone: { status: 'pending' } }))
      await loading
      return api.activeCaptcha.value
    })

    expect(shown).toBeNull()
  })

  it('counts a live captcha_detected down to the shared server deadline, not the full timeout', () => {
    const left = withCaptchaStatus((api) => {
      const handler = (mockSubscribe.mock.calls.at(-1) as unknown as [string, (e: unknown) => void])[1]
      const sentAt = Date.now()
      handler({
        event_type: 'captcha_detected',
        payload: {
          captcha_id: 'live',
          url: 'https://example.test/live',
          captcha_type: 'recaptcha',
          timeout_seconds: 120,
          expires_at: new Date(sentAt + 90_000).toISOString(),
          timestamp: new Date(sentAt).toISOString(),
          message: '',
        },
      })
      return { left: api.timeRemaining.value, total: api.activeCaptcha.value?.timeout_seconds }
    })

    expect(left).toEqual({ left: 90, total: 120 })
  })

  it.each([
    ['no expires_at', (sentAt: number) => ({ timestamp: new Date(sentAt).toISOString() })],
    ['expires_at but no timestamp', (sentAt: number) => ({ expires_at: new Date(sentAt + 90_000).toISOString() })],
  ])('falls back to timeout_seconds for a legacy event with %s', (_label, times) => {
    const left = withCaptchaStatus((api) => {
      const handler = (mockSubscribe.mock.calls.at(-1) as unknown as [string, (e: unknown) => void])[1]
      handler({
        event_type: 'captcha_detected',
        payload: {
          captcha_id: 'legacy',
          url: 'https://example.test/legacy',
          captcha_type: 'recaptcha',
          timeout_seconds: 120,
          message: '',
          ...times(Date.now()),
        },
      })
      return api.timeRemaining.value
    })

    expect(left).toBe(120)
  })

  it('starts no countdown when the reply arrives after the scope is disposed', async () => {
    vi.useFakeTimers()
    try {
      let reply!: (v: unknown) => void
      get.mockImplementation(() => new Promise((r) => (reply = r)))
      const scope = effectScope()
      const api = scope.run(() => useCaptchaStatus())!
      const loading = api.loadPendingCaptchas()
      scope.stop()
      reply(pendingReply({ late: { status: 'pending' } }))
      await loading

      expect(api.activeCaptcha.value).toBeNull()
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })

  it('records no failure when the request rejects after the scope is disposed', async () => {
    let fail!: (e: unknown) => void
    get.mockImplementation(() => new Promise((_, r) => (fail = r)))
    const scope = effectScope()
    const api = scope.run(() => useCaptchaStatus())!
    const loading = api.loadPendingCaptchas()
    scope.stop()
    fail(new Error('late'))
    await loading

    expect(api.pendingLoadFailed.value).toBe(false)
  })
})

describe('restore follows the session (#23455)', () => {
  const get = apiClient.call as unknown as ReturnType<typeof vi.fn>
  // Signing out makes a request of its own (the playback cookies), so only the loads are counted.
  const pendingLoads = () => get.mock.calls.filter(([, path]) => path === '/api/captcha/pending').length
  const signIn = () => useUserStore().login({ id: '1', username: 'jane' } as never, { token: 't' })
  // The kit's class: the guard is isHttpError (instanceof).
  const unauthorized = () => new HttpError(401, 'Unauthorized')

  beforeEach(() => {
    get.mockReset()
    mockLoggerError.mockReset()
  })

  it('makes no call while signed out', async () => {
    get.mockResolvedValue(pendingReply({}))
    withCaptchaStatus(() => undefined)
    await nextTick()
    expect(get).not.toHaveBeenCalled()
  })

  it('loads once on the sign-in transition', async () => {
    get.mockResolvedValue(pendingReply({ waiting: { status: 'pending' } }))
    const shown = await withCaptchaStatus(async (api) => {
      signIn()
      await vi.waitFor(() => expect(api.activeCaptcha.value).not.toBeNull())
      return api.activeCaptcha.value
    })
    expect(get).toHaveBeenCalledExactlyOnceWith('get', '/api/captcha/pending', { signal: expect.any(AbortSignal) })
    expect(shown?.captcha_id).toBe('waiting')
  })

  it('treats a 401 as signed out, not as a failed restore', async () => {
    get.mockRejectedValue(unauthorized())
    const failed = await withCaptchaStatus(async (api) => {
      await api.loadPendingCaptchas()
      return api.pendingLoadFailed.value
    })
    expect(failed).toBe(false)
    expect(mockLoggerError).not.toHaveBeenCalled()
  })

  it('drops a reply that lands after sign-out', async () => {
    let answer: (reply: unknown) => void = () => undefined
    get.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    const after = await withCaptchaStatus(async (api) => {
      signIn()
      await vi.waitFor(() => expect(get).toHaveBeenCalledOnce())
      useUserStore().logout()
      await nextTick()
      const { signal } = get.mock.calls[0][2] as { signal: AbortSignal }
      expect(signal.aborted).toBe(true) // the request is cancelled, so no retry goes out signed out
      answer(pendingReply({ late: { status: 'pending' } }))
      await new Promise((resolve) => setTimeout(resolve, 0))
      return { active: api.activeCaptcha.value, failed: api.pendingLoadFailed.value }
    })
    expect(after).toEqual({ active: null, failed: false })
  })

  it('resets on sign-out without loading, and loads again on the next sign-in', async () => {
    get.mockResolvedValue(pendingReply({ waiting: { status: 'pending' } }))
    const seen = await withCaptchaStatus(async (api) => {
      signIn()
      await vi.waitFor(() => expect(api.activeCaptcha.value).not.toBeNull())
      useUserStore().logout()
      await nextTick()
      const { activeCaptcha, pendingLoadFailed } = api
      const afterOut = { active: activeCaptcha.value, failed: pendingLoadFailed.value, calls: pendingLoads() }
      signIn()
      await vi.waitFor(() => expect(api.activeCaptcha.value).not.toBeNull())
      return { afterOut, calls: pendingLoads() }
    })
    expect(seen.afterOut).toEqual({ active: null, failed: false, calls: 1 })
    expect(seen.calls).toBe(2)
  })
})

describe('useCaptchaStatus after lost events (#24556)', () => {
  it('reads the waiting CAPTCHAs again on a resync', async () => {
    mockSubscribe.mockClear()
    vi.mocked(apiClient.call).mockReset().mockResolvedValue({ data: { pending_captchas: {} } } as never)
    useUserStore().$patch({ authState: { isAuthenticated: true } } as never)
    const scope = effectScope()
    scope.run(() => useCaptchaStatus())
    await nextTick()
    vi.mocked(apiClient.call).mockClear()

    const onResync = (mockSubscribe.mock.calls[0] as unknown[])[2] as () => void
    onResync()
    await nextTick()

    expect(apiClient.call).toHaveBeenCalledWith('get', '/api/captcha/pending', expect.anything())
    scope.stop()
  })
})
