// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * #22144: the SLM noVNC tool shows the desktop of a selected FLEET endpoint.
 * The SLM lists a path on its own origin. The tab opens it signed in, draws the desktop on that socket in the
 * page, and says "Connected" when the desktop says so. noVNC's client is replaced by a stand-in.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import NoVNCTool from './NoVNCTool.vue'
import en from '@/locales/en.json'
import { VNC_CONNECT_TIMEOUT_MS, VNC_RELAY_CONNECT_TIMEOUT_MS, vncSocketUrl } from '@/config/vnc-client'

const PATH = '/slm/api/ws/vnc/c1'
const SIGN_IN = 'x'.repeat(12)
const T = en.tools.admin.noVNCTool

const getVncEndpoints = vi.fn()
vi.mock('@/composables/useSlmApi', () => ({
  useSlmApi: () => ({ getVncEndpoints }),
}))
const readSlmToken = vi.hoisted(() => vi.fn())
vi.mock('@/utils/authStorage', async (importOriginal) => ({ ...(await importOriginal() as object), readSlmToken }))

const { FakeClient } = vi.hoisted(() => {
  class FakeClient extends EventTarget {
    static made: FakeClient[] = []
    static refuses = false
    scaleViewport = false
    left = false
    sendCtrlAltDel = vi.fn()
    sendKey = vi.fn()
    clipboardPasteFrom = vi.fn()
    constructor(public target: Element, public channel: unknown) {
      super()
      FakeClient.made.push(this)
      if (FakeClient.refuses) throw new Error('no client')
      target.append(document.createElement('canvas'))
    }
    disconnect(): void { this.left = true }
  }
  return { FakeClient }
})
vi.mock('@novnc/novnc', () => ({ default: FakeClient }))

class FakeSocket extends EventTarget {
  close = vi.fn()
  constructor(public url: string, public protocols?: string[]) { super() }
}

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

const endpoint = (id: string, hostname: string) => ({
  credential_id: id, node_id: `n-${id}`, hostname, ip_address: '203.0.113.7', vnc_type: 'desktop', name: null,
  port: 6080, websocket_url: `/slm/api/ws/vnc/${id}`, is_active: true,
})
const fleet = (...endpoints: object[]) => ({ endpoints, total: endpoints.length })

let wrapper: VueWrapper
const client = () => FakeClient.made[FakeClient.made.length - 1]
const socket = () => client().channel as FakeSocket
const shown = () => wrapper.find('[data-testid="vnc-screen"]').exists()

async function mountTool(): Promise<void> {
  wrapper = mount(NoVNCTool, { global: { plugins: [i18n] } })
  await flushPromises()
}

async function press(text: string): Promise<void> {
  await wrapper.findAll('button').find((button) => button.text() === text)!.trigger('click')
  await vi.dynamicImportSettled()
  await flushPromises()
}

/** What a browser and noVNC do when the relay closes the socket: the socket's event first, then the client's. */
async function relayCloses(code: number): Promise<void> {
  socket().dispatchEvent(Object.assign(new Event('close'), { code, reason: 'the relay says why' }))
  client().dispatchEvent(new CustomEvent('disconnect', { detail: { clean: false } }))
  await flushPromises()
}

beforeEach(() => {
  FakeClient.made = []
  FakeClient.refuses = false
  readSlmToken.mockReturnValue(SIGN_IN)
  getVncEndpoints.mockReset().mockResolvedValue(fleet(endpoint('c1', 'fleet-a')))
  vi.stubGlobal('WebSocket', FakeSocket)
})
afterEach(() => {
  wrapper.unmount()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('the list of desktops', () => {
  it('offers the fleet endpoints whose address is a path on this origin', async () => {
    await mountTool()
    const options = wrapper.findAll('select option')
    expect(options).toHaveLength(1)
    expect(options[0].text()).toContain('fleet-a')
    expect(wrapper.text()).not.toContain(T.endpointsFailed)
  })

  it('a failed discovery shows an error, and a successful refresh clears it', async () => {
    getVncEndpoints.mockReset().mockRejectedValueOnce(new Error('down')).mockResolvedValue(fleet(endpoint('c1', 'fleet-a')))
    await mountTool()
    expect(wrapper.text()).toContain(T.endpointsFailed)
    await wrapper.find('button[title]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain(T.endpointsFailed)
    expect(wrapper.findAll('select option')).toHaveLength(1)
  })
})

describe('connecting', () => {
  it('opens the relay signed in, with nothing of the sign-in in the address', async () => {
    await mountTool()
    await press(T.connect)
    expect(socket().protocols).toEqual(['bearer', SIGN_IN])
    expect(socket().url).toBe(`${window.location.origin.replace('http', 'ws')}${PATH}`)
    expect(socket().url).not.toContain(SIGN_IN)
  })

  it('draws the desktop in the page and opens no address of a node', async () => {
    await mountTool()
    await press(T.connect)
    client().dispatchEvent(new CustomEvent('connect'))
    await flushPromises()
    expect(wrapper.get('[data-testid="vnc-screen"]').find('canvas').exists()).toBe(true)
    expect(client().scaleViewport).toBe(true)
    expect(wrapper.find('iframe').exists()).toBe(false)
  })

  it('is connected when the desktop answers, not when its socket is there', async () => {
    await mountTool()
    await press(T.connect)
    expect(wrapper.text()).not.toContain(T.connected)
    expect(wrapper.find('select').attributes('disabled')).toBeDefined()
    expect(wrapper.find('button[title]').attributes('disabled')).toBeDefined()
    client().dispatchEvent(new CustomEvent('connect'))
    await flushPromises()
    expect(wrapper.text()).toContain(T.connected)
  })

  it.each([
    [4001, T.closedSignIn],
    [4003, T.closedForbidden],
    [4404, T.closedNotFound],
    [1011, T.closedUnreachable],
    [1013, T.closedSessionUnchecked],
    [1006, T.connectFailed],
  ])('a relay that closes with %i says what is wrong and shows no desktop', async (code, text) => {
    await mountTool()
    await press(T.connect)
    await relayCloses(code)
    expect(wrapper.text()).toContain(text.replace('{name}', 'fleet-a (desktop)'))
    expect(shown()).toBe(false)
  })

  it('closes the socket it opened when the client cannot be made', async () => {
    FakeClient.refuses = true
    await mountTool()
    await press(T.connect)
    expect(socket().close).toHaveBeenCalledTimes(1)
    expect(shown()).toBe(false)
  })

  it('waits longer for a desktop than the relay waits for its node', () => {
    expect(VNC_CONNECT_TIMEOUT_MS).toBeGreaterThan(VNC_RELAY_CONNECT_TIMEOUT_MS)
  })

  it('a desktop that never answers is given up', async () => {
    await mountTool()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    await wrapper.findAll('button').find((button) => button.text() === T.connect)!.trigger('click')
    await vi.advanceTimersByTimeAsync(VNC_CONNECT_TIMEOUT_MS)
    expect(wrapper.text()).toContain(T.connectFailed.replace('{name}', 'fleet-a (desktop)'))
    expect(shown()).toBe(false)
  })
})

describe('an open desktop', () => {
  beforeEach(async () => {
    await mountTool()
    await press(T.connect)
    client().dispatchEvent(new CustomEvent('connect'))
    await flushPromises()
  })

  it('types, sends Ctrl+Alt+Del and pastes through the client that holds the connection', async () => {
    vi.stubGlobal('navigator', { clipboard: { readText: vi.fn().mockResolvedValue('from here') } })
    await press('Ctrl+Alt+Del')
    await press('📋 Paste')
    await press('⌨ Type Text')
    const field = document.body.querySelector('textarea, input[type="text"]') as HTMLTextAreaElement
    field.value = 'aē\n'
    field.dispatchEvent(new Event('input'))
    await flushPromises()
    const type = [...document.body.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Type')!
    type.click()
    await flushPromises()
    expect(client().sendCtrlAltDel).toHaveBeenCalledTimes(1)
    expect(client().clipboardPasteFrom).toHaveBeenCalledWith('from here')
    expect(client().sendKey.mock.calls).toEqual([[0x61, null], [0x01000113, null], [0xff0d, null]])
  })

  it('takes its screenshot from the picture on the page', async () => {
    const picture = vi.spyOn(HTMLCanvasElement.prototype, 'toDataURL').mockReturnValue('data:image/png;base64,eHl6')
    await press('📷 Screenshot')
    expect(document.body.querySelector('img')?.getAttribute('src')).toBe('data:image/png;base64,eHl6')
    picture.mockRestore()
  })

  it('says in the language of the page that there is no picture yet', async () => {
    wrapper.get('[data-testid="vnc-screen"]').find('canvas').element.remove()
    await press('📷 Screenshot')
    expect(wrapper.text()).toContain(T.noPictureYet)
  })

  it('makes the drawn desktop full screen', async () => {
    const screen = wrapper.get('[data-testid="vnc-screen"]').element as HTMLElement
    screen.requestFullscreen = vi.fn()
    document.body.append(wrapper.element)
    await press('⛶ Fullscreen')
    expect(screen.requestFullscreen).toHaveBeenCalledTimes(1)
  })

  it('that ends by itself says so', async () => {
    await relayCloses(1000)
    expect(wrapper.text()).toContain(T.connectionLost.replace('{name}', 'fleet-a (desktop)'))
    expect(shown()).toBe(false)
  })

  it('that the user ends is left without an error', async () => {
    await press(T.disconnect)
    expect(client().left).toBe(true)
    expect(shown()).toBe(false)
    expect(wrapper.text()).not.toContain(T.connectionLost.replace('{name}', 'fleet-a (desktop)'))
  })
})

describe('the address of the relay', () => {
  it('is on the origin of the page, whose scheme it follows', () => {
    vi.stubGlobal('location', new URL('https://console.test/slm/tools'))
    expect(vncSocketUrl(PATH)).toBe(`wss://console.test${PATH}`)
  })
})
