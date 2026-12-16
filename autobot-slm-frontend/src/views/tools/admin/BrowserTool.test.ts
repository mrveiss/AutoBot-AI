// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import BrowserTool from './BrowserTool.vue'
import { HttpError } from '@autobot/ui'
import { backendClient } from '@/testing/mockAutobotBackendClient'
import en from '@/locales/en.json'

/**
 * The status indicator reflects the browser VM's real state (#15228).
 *
 * It read `data.status` and compared it to `'connected'` / `'ready'`. The
 * route sends neither that field nor those values, so the dot was red however
 * healthy the VM was. Asserting the call succeeds passed the whole time —
 * these assert what the dot ends up showing.
 */

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ token: 'test-token' }),
}))

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function mountWithStatus(body: unknown) {
  backendClient.get.mockResolvedValue(body)
  const wrapper = mount(BrowserTool, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

function indicatorClasses(wrapper: Awaited<ReturnType<typeof mountWithStatus>>): string {
  return wrapper.find('div.w-2.h-2.rounded-full').classes().join(' ')
}

describe('BrowserTool status indicator', () => {
  beforeEach(() => {
    backendClient.get.mockReset()
    backendClient.post.mockReset()
  })

  it('reads connected when the route reports a healthy browser VM', async () => {
    const wrapper = await mountWithStatus({
      success: true,
      browser_vm: { url: 'http://browser.invalid:1', status: 'healthy' },
      security: { fleet_membership_source: 'slm_node_registry' },
    })
    expect(indicatorClasses(wrapper)).toContain('bg-autobot-dot-ok')
    expect(wrapper.text()).toContain(en.tools.admin.browserTool.status.connected)
  })

  it('distinguishes degraded from unavailable', async () => {
    const degraded = await mountWithStatus({ browser_vm: { status: 'degraded' } })
    expect(indicatorClasses(degraded)).toContain('bg-autobot-dot-warn')

    const down = await mountWithStatus({ browser_vm: { status: 'unavailable' } })
    expect(indicatorClasses(down)).toContain('bg-autobot-dot-bad')
  })

  it('does not read connected from the top-level field the route never sends', async () => {
    // Exactly the body the old client believed in. If the component reverts to
    // `data.status`, this goes green and this test fails.
    const wrapper = await mountWithStatus({ status: 'connected' })
    expect(indicatorClasses(wrapper)).not.toContain('bg-autobot-dot-ok')
    expect(wrapper.text()).toContain(en.tools.admin.browserTool.status.unknown)
  })

  it('shows "unknown", not "disconnected", when the field is absent', async () => {
    // The vacuity probe: a missing field must not read as a confident "down",
    // or a renamed field would be indistinguishable from a dead VM.
    const wrapper = await mountWithStatus({ success: true, browser_vm: {} })
    expect(wrapper.text()).toContain(en.tools.admin.browserTool.status.unknown)
    expect(indicatorClasses(wrapper)).toContain('bg-autobot-dot-idle')
  })

  it('flags a degraded fleet source so a stale exception set is never silent', async () => {
    const wrapper = await mountWithStatus({
      browser_vm: { status: 'healthy' },
      security: { fleet_membership_source: 'ssot_fallback' },
    })
    expect(wrapper.text()).toContain(en.tools.admin.browserTool.fleetDegraded)
  })

  it('does not flag a healthy fleet source', async () => {
    const wrapper = await mountWithStatus({
      browser_vm: { status: 'healthy' },
      security: { fleet_membership_source: 'slm_node_registry' },
    })
    expect(wrapper.text()).not.toContain(en.tools.admin.browserTool.fleetDegraded)
  })

  it('surfaces the backend rejection reason verbatim', async () => {
    const wrapper = await mountWithStatus({ browser_vm: { status: 'unavailable' } })

    const detail = "Refused: '10.0.0.5' resolves to a non-public address and is neither a loopback host nor a node the fleet registry knows."
    backendClient.post.mockRejectedValue(new HttpError(400, 'Bad Request', { detail }))
    await wrapper.get('input[type="text"]').setValue('https://example.test/')
    await wrapper.get('button').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(detail)
    expect(wrapper.text()).not.toContain('whitelist')
  })
})

/** The address bar and the first button (Start, until connected) of a mounted tool. */
async function startWith(address: string) {
  const wrapper = await mountWithStatus({ browser_vm: { status: 'unavailable' } })
  backendClient.post.mockReset()
  backendClient.post.mockResolvedValue({})
  await wrapper.get('input[type="text"]').setValue(address)
  await wrapper.findAll('button').find((b) => b.text() === en.tools.admin.browserTool.startBrowser)!.trigger('click')
  await flushPromises()
  return wrapper
}

function postedPaths(): string[] {
  return backendClient.post.mock.calls.map((call) => call[0] as string)
}

describe('BrowserTool Start needs a real http(s) URL (#22142)', () => {
  beforeEach(() => {
    backendClient.get.mockReset()
    backendClient.post.mockReset()
  })

  it('cannot submit the empty default: Start is disabled and nothing is posted', async () => {
    const wrapper = await mountWithStatus({ browser_vm: { status: 'unavailable' } })
    const start = wrapper.findAll('button').find((b) => b.text() === en.tools.admin.browserTool.startBrowser)!
    expect(start.attributes('disabled')).toBeDefined()
    await start.trigger('click')
    expect(backendClient.post).not.toHaveBeenCalled()
  })

  it.each(['/', 'javascript:history.back()', 'ftp://host.test/x', 'not a url'])(
    'refuses %j with the localised message and no request',
    async (address) => {
      const wrapper = await startWith(address)
      expect(backendClient.post).not.toHaveBeenCalled()
      expect(wrapper.text()).toContain(en.tools.admin.browserTool.invalidUrl)
    },
  )

  it('posts a valid https URL to navigate', async () => {
    await startWith('https://example.test/page')
    expect(backendClient.post).toHaveBeenCalledWith('/browser/mcp/navigate', { url: 'https://example.test/page' })
  })
})

describe('BrowserTool history buttons use real history routes (#22142)', () => {
  beforeEach(() => {
    backendClient.get.mockReset()
    backendClient.post.mockReset()
  })

  it.each([
    ['back', '/playwright/back'],
    ['forward', '/playwright/forward'],
    ['refresh', '/playwright/reload'],
  ])('%s posts %s and never a javascript: URL', async (label, route) => {
    const wrapper = await startWith('https://example.test/')
    backendClient.post.mockClear()
    const title = en.tools.admin.browserTool[label as 'back' | 'forward' | 'refresh']
    await wrapper.get(`button[title="${title}"]`).trigger('click')
    await flushPromises()
    expect(postedPaths()[0]).toBe(route)
    expect(JSON.stringify(backendClient.post.mock.calls)).not.toContain('javascript:')
    expect(postedPaths()).not.toContain('/browser/mcp/navigate')
  })
})

describe('BrowserTool shows the page and follows history (#22142)', () => {
  beforeEach(() => {
    backendClient.get.mockReset()
    backendClient.post.mockReset()
  })

  const goButton = (w: Awaited<ReturnType<typeof startWith>>) =>
    w.findAll('button').find((b) => b.text() === en.tools.admin.browserTool.go)!

  it('renders the image the screenshot route returns as base64_image', async () => {
    const wrapper = await mountWithStatus({ browser_vm: { status: 'unavailable' } })
    backendClient.post.mockReset()
    backendClient.post.mockImplementation(async (path: string) =>
      path === '/browser/mcp/screenshot' ? { base64_image: 'QUJD' } : {},
    )
    await wrapper.get('input[type="text"]').setValue('https://example.test/')
    await wrapper.findAll('button').find((b) => b.text() === en.tools.admin.browserTool.startBrowser)!.trigger('click')
    await flushPromises()
    expect(wrapper.get('img').attributes('src')).toBe('data:image/png;base64,QUJD')
  })

  it('disables Go with a localised hint while the URL is empty or invalid', async () => {
    const wrapper = await startWith('https://example.test/')
    await wrapper.get('input[type="text"]').setValue('')
    expect(goButton(wrapper).attributes('disabled')).toBeDefined()
    await wrapper.get('input[type="text"]').setValue('ftp://host.test/')
    expect(goButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain(en.tools.admin.browserTool.invalidUrl)
    await wrapper.get('input[type="text"]').setValue('https://example.test/')
    expect(goButton(wrapper).attributes('disabled')).toBeUndefined()
  })

  it.each([
    ['back', '/playwright/back'],
    ['forward', '/playwright/forward'],
    ['refresh', '/playwright/reload'],
  ])('%s moves the URL bar to the url the backend returns and shows its screenshot', async (label, route) => {
    const wrapper = await startWith('https://example.test/')
    backendClient.post.mockReset()
    backendClient.post.mockResolvedValue({ url: 'https://landed.test/prev', screenshot: 'WFla' })
    const title = en.tools.admin.browserTool[label as 'back' | 'forward' | 'refresh']
    await wrapper.get(`button[title="${title}"]`).trigger('click')
    await flushPromises()
    expect(postedPaths()).toEqual([route])
    expect((wrapper.get('input[type="text"]').element as HTMLInputElement).value).toBe('https://landed.test/prev')
    expect(wrapper.get('img').attributes('src')).toBe('data:image/png;base64,WFla')
  })

  it('leaves the address bar alone when the history reply url is not browsable', async () => {
    const wrapper = await startWith('https://example.test/')
    backendClient.post.mockReset()
    backendClient.post.mockResolvedValue({ url: 'about:blank', screenshot: 'WFla' })
    const title = en.tools.admin.browserTool.back
    await wrapper.get(`button[title="${title}"]`).trigger('click')
    await flushPromises()
    expect((wrapper.get('input[type="text"]').element as HTMLInputElement).value).toBe('https://example.test/')
    expect(goButton(wrapper).attributes('disabled')).toBeUndefined()
  })
})

describe('BrowserTool drops replies that a newer action superseded (#22142)', () => {
  beforeEach(() => {
    backendClient.get.mockReset()
    backendClient.post.mockReset()
  })

  const deferred = <T,>() => {
    let resolve!: (v: T) => void
    const promise = new Promise<T>((r) => { resolve = r })
    return { promise, resolve }
  }
  const addressOf = (w: Awaited<ReturnType<typeof startWith>>) =>
    (w.get('input[type="text"]').element as HTMLInputElement).value

  it('keeps the Refresh address and screenshot when a delayed Back reply arrives after it', async () => {
    const wrapper = await startWith('https://example.test/')
    const back = deferred<Record<string, unknown>>()
    backendClient.post.mockReset()
    backendClient.post.mockImplementation((path: string) =>
      path === '/playwright/back' ? back.promise : Promise.resolve({ url: 'https://refreshed.test/', screenshot: 'UkVG' }),
    )
    await wrapper.get(`button[title="${en.tools.admin.browserTool.back}"]`).trigger('click')
    await wrapper.get(`button[title="${en.tools.admin.browserTool.refresh}"]`).trigger('click')
    await flushPromises()
    back.resolve({ url: 'https://older.test/', screenshot: 'QkFD' })
    await flushPromises()
    expect(addressOf(wrapper)).toBe('https://refreshed.test/')
    expect(wrapper.get('img').attributes('src')).toBe('data:image/png;base64,UkVG')
  })

  it('drops the screenshot of an older navigate once a newer one started, and keeps loading for the newer one', async () => {
    const wrapper = await startWith('https://example.test/')
    const firstShot = deferred<Record<string, unknown>>()
    const secondNav = deferred<Record<string, unknown>>()
    let navs = 0
    let shots = 0
    backendClient.post.mockReset()
    backendClient.post.mockImplementation((path: string) => {
      if (path === '/browser/mcp/navigate') {
        navs += 1
        return navs === 1 ? Promise.resolve({}) : secondNav.promise
      }
      shots += 1
      return shots === 1 ? firstShot.promise : Promise.resolve({ base64_image: 'TkVX' })
    })
    const go = () => wrapper.findAll('button').find((b) => b.text() === en.tools.admin.browserTool.go)!
    await wrapper.get('input[type="text"]').setValue('https://a.test/')
    await wrapper.get('input[type="text"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    await wrapper.get('input[type="text"]').setValue('https://b.test/')
    await wrapper.get('input[type="text"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    firstShot.resolve({ base64_image: 'T0xE' })
    await flushPromises()
    // The older navigate must neither paint its screenshot nor end the newer one's loading state.
    expect(wrapper.find('img').exists()).toBe(false)
    expect(go().attributes('disabled')).toBeDefined()
    secondNav.resolve({})
    await flushPromises()
    expect(wrapper.get('img').attributes('src')).toBe('data:image/png;base64,TkVX')
    expect(go().attributes('disabled')).toBeUndefined()
  })

  it('requests no screenshot for a navigate whose own post resolves after a newer navigate started', async () => {
    const wrapper = await startWith('https://example.test/')
    const firstNav = deferred<Record<string, unknown>>()
    let navs = 0
    backendClient.post.mockReset()
    backendClient.post.mockImplementation((path: string) => {
      if (path === '/browser/mcp/navigate') {
        navs += 1
        return navs === 1 ? firstNav.promise : Promise.resolve({})
      }
      return Promise.resolve({ base64_image: 'TkVX' })
    })
    await wrapper.get('input[type="text"]').setValue('https://a.test/')
    await wrapper.get('input[type="text"]').trigger('keydown', { key: 'Enter' })
    await wrapper.get('input[type="text"]').setValue('https://b.test/')
    await wrapper.get('input[type="text"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    const shotsBefore = backendClient.post.mock.calls.filter((c) => c[0] === '/browser/mcp/screenshot').length
    expect(shotsBefore).toBe(1)
    firstNav.resolve({})
    await flushPromises()
    expect(backendClient.post.mock.calls.filter((c) => c[0] === '/browser/mcp/screenshot')).toHaveLength(1)
    expect(wrapper.get('img').attributes('src')).toBe('data:image/png;base64,TkVX')
  })

  it.each([
    ['back', '/playwright/back'],
    ['forward', '/playwright/forward'],
    ['refresh', '/playwright/reload'],
  ])('a pending %s reply that arrives after Close restores neither the address nor the picture', async (label, route) => {
    const wrapper = await startWith('https://example.test/')
    const pending = deferred<Record<string, unknown>>()
    backendClient.post.mockReset()
    backendClient.post.mockImplementation((path: string) =>
      path === route ? pending.promise : Promise.resolve({ base64_image: 'TkVX' }),
    )
    const title = en.tools.admin.browserTool[label as 'back' | 'forward' | 'refresh']
    await wrapper.get(`button[title="${title}"]`).trigger('click')
    await wrapper.findAll('button').find((b) => b.text() === en.tools.admin.browserTool.closeBrowser)!.trigger('click')
    pending.resolve({ url: 'https://older.test/', screenshot: 'QkFD' })
    await flushPromises()
    expect((wrapper.get('input[type="text"]').element as HTMLInputElement).value).toBe('https://example.test/')
    expect(wrapper.find('img').exists()).toBe(false)
  })

  it('keeps a new session after Close and Start when an old pending history reply arrives late', async () => {
    const wrapper = await startWith('https://example.test/')
    const old = deferred<Record<string, unknown>>()
    backendClient.post.mockReset()
    backendClient.post.mockImplementation((path: string) =>
      path === '/playwright/back' ? old.promise : Promise.resolve({ base64_image: 'TkVX' }),
    )
    await wrapper.get(`button[title="${en.tools.admin.browserTool.back}"]`).trigger('click')
    await wrapper.findAll('button').find((b) => b.text() === en.tools.admin.browserTool.closeBrowser)!.trigger('click')
    await wrapper.findAll('button').find((b) => b.text() === en.tools.admin.browserTool.startBrowser)!.trigger('click')
    await flushPromises()
    expect(wrapper.get('img').attributes('src')).toBe('data:image/png;base64,TkVX')
    old.resolve({ url: 'https://older.test/', screenshot: 'QkFD' })
    await flushPromises()
    expect((wrapper.get('input[type="text"]').element as HTMLInputElement).value).toBe('https://example.test/')
    expect(wrapper.get('img').attributes('src')).toBe('data:image/png;base64,TkVX')
  })

  it('leaves loading false and the buttons enabled after a navigate supersedes a pending Back', async () => {
    // Back is only reachable first: while navigate runs, the history buttons are disabled.
    const wrapper = await startWith('https://example.test/')
    const back = deferred<Record<string, unknown>>()
    const nav = deferred<Record<string, unknown>>()
    backendClient.post.mockReset()
    backendClient.post.mockImplementation((path: string) => {
      if (path === '/playwright/back') return back.promise
      if (path === '/browser/mcp/navigate') return nav.promise
      return Promise.resolve({ base64_image: 'TkVX' })
    })
    const backBtn = () => wrapper.get(`button[title="${en.tools.admin.browserTool.back}"]`)
    await backBtn().trigger('click')
    await wrapper.get('input[type="text"]').setValue('https://a.test/')
    await wrapper.get('input[type="text"]').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(backBtn().attributes('disabled')).toBeDefined()
    back.resolve({ url: 'https://older.test/', screenshot: 'QkFD' })
    await flushPromises()
    expect(backBtn().attributes('disabled')).toBeDefined()
    expect((wrapper.get('input[type="text"]').element as HTMLInputElement).value).toBe('https://a.test/')
    nav.resolve({})
    await flushPromises()
    expect(backBtn().attributes('disabled')).toBeUndefined()
    expect(wrapper.findAll('button').find((b) => b.text() === en.tools.admin.browserTool.go)!.attributes('disabled')).toBeUndefined()
    expect(wrapper.get('img').attributes('src')).toBe('data:image/png;base64,TkVX')
  })

  it('a second Start click while the first is loading posts nothing', async () => {
    const wrapper = await mountWithStatus({ browser_vm: { status: 'unavailable' } })
    const first = deferred<Record<string, unknown>>()
    let navs = 0
    backendClient.post.mockReset()
    backendClient.post.mockImplementation((path: string) => {
      if (path === '/browser/mcp/navigate') {
        navs += 1
        return first.promise
      }
      return Promise.resolve({ base64_image: 'TkVX' })
    })
    const start = () => wrapper.findAll('button').find((b) => b.text() === en.tools.admin.browserTool.startBrowser)!
    await wrapper.get('input[type="text"]').setValue('https://a.test/')
    await start().trigger('click')
    await flushPromises()
    expect(start().attributes('disabled')).toBeDefined()
    await start().trigger('click')
    await flushPromises()
    expect(navs).toBe(1)
    first.resolve({})
    await flushPromises()
    expect(wrapper.get('img').attributes('src')).toBe('data:image/png;base64,TkVX')
  })
})
