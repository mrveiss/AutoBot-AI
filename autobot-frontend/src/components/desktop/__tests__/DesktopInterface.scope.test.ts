// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * #22311: every control names the node the viewer connected to; a "desktop moved" refusal takes the viewer
 * down and asks for a reconnect. #22312: a chat's own host is named with its chat, a general host is not.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'
import { HttpError } from '@autobot/ui'

const post = vi.fn<(path: string, body?: unknown) => Promise<unknown>>()
const lookUp = vi.fn()
const lockScope = vi.fn()
const release = vi.fn(async () => null)
const held = { value: false }
vi.mock('@/composables/useDesktopVm', () => ({ lookUpDesktopVm: () => lookUp() }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }))
vi.mock('@/composables/useDesktopControlLock', () => ({
  useDesktopControlLock: (_host: unknown, _type: string, scope: () => Record<string, string>) => {
    lockScope.mockImplementation(scope)
    return {
      owner: ref(null), humanActive: ref(false), isMine: ref(held.value), mayControl: ref(true), loading: ref(false),
      refreshStatus: vi.fn(), takeControl: vi.fn(), releaseControl: release,
    }
  }
}))
vi.mock('@/composables/usePollingJob', () => ({ usePollingJob: () => ({ start: vi.fn() }) }))
vi.mock('@/stores/useChatStore', () => ({
  useChatStore: () => ({ currentSessionId: 'chat-a', getDesktopUrl: (_s: string, h: { host: string }) => `https://${h.host}/vnc.html?a=1` })
}))
vi.mock('@/utils/ApiClient', () => ({ default: { get: vi.fn(), post: (p: string, b?: unknown) => post(p, b) } }))
vi.mock('@/components/desktop/DesktopContextPanel.vue', () => ({ default: { template: '<div />' } }))

import DesktopInterface from '../DesktopInterface.vue'
import { DESKTOP_VM_HOST_ID } from '@/config/vnc-client'

const vmHost = { id: DESKTOP_VM_HOST_ID, name: 'Desktop', host: 'old.example.test', novnc_port: 6090, capabilities: ['vnc'] }
const ownHost = { id: 's1', name: 'Mine', host: 'mine.example.test', novnc_port: 6090, capabilities: ['vnc'] }
const node = (name: string) => ({ endpoint: { host: `${name}.example.test`, port: 6090, node_id: name } })
const moved = () => new HttpError(409, 'refused', { detail: { code: 'desktop_moved', message: 'English' } })

async function mountWith(host: Record<string, unknown>) {
  const wrapper = mount(DesktopInterface, { props: { host } as never, global: { mocks: { $t: (k: string) => k } } })
  await flushPromises()
  return wrapper
}

describe('DesktopInterface request scope', () => {
  beforeEach(() => {
    post.mockReset().mockResolvedValue({ status: 'success', message: 'ok' })
    release.mockClear()
    held.value = false
    lookUp.mockReset().mockResolvedValue(node('node-a'))
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, type: 'opaque' })))
  })
  afterEach(() => vi.unstubAllGlobals())

  it('loads the node the server names and sends that node with a control', async () => {
    const wrapper = await mountWith(vmHost)
    await wrapper.vm.$.setupState.sendCtrlAltDel()
    expect(wrapper.vm.$.setupState.vncUrl).toContain('node-a.example.test')
    expect(post.mock.calls[0][0]).toContain('/vnc/key?node_id=node-a')
    wrapper.unmount()
  })

  it('a desktop-moved refusal asks for a reconnect and keeps naming the old node until then', async () => {
    const wrapper = await mountWith(vmHost)
    post.mockRejectedValue(moved())
    await wrapper.vm.$.setupState.sendCtrlAltDel()
    await flushPromises()
    expect(wrapper.vm.$.setupState.error).toBe('desktop.interface.desktopMoved')
    expect(wrapper.vm.$.setupState.vncUrl).toBe('')
    await wrapper.vm.$.setupState.checkConnection() // a reachable probe must not clear the prompt
    expect(wrapper.vm.$.setupState.error).toBe('desktop.interface.desktopMoved')
    await wrapper.vm.$.setupState.sendCtrlAltDel()
    expect(post.mock.calls[1][0]).toContain('node_id=node-a')

    lookUp.mockResolvedValue(node('node-b'))
    post.mockResolvedValue({ status: 'success', message: 'ok' })
    await wrapper.vm.$.setupState.reconnect()
    await flushPromises()
    await wrapper.vm.$.setupState.sendCtrlAltDel()
    expect(wrapper.vm.$.setupState.error).toBeNull()
    expect(wrapper.vm.$.setupState.vncUrl).toContain('node-b.example.test')
    expect(post.mock.calls[2][0]).toContain('node_id=node-b')
    wrapper.unmount()
  })

  it('ignores a refusal for the old node that arrives after a reconnect', async () => {
    const wrapper = await mountWith(vmHost)
    let refuse!: (reason: unknown) => void
    post.mockImplementationOnce(() => new Promise((_resolve, reject) => { refuse = reject }))
    const late = wrapper.vm.$.setupState.sendCtrlAltDel()
    lookUp.mockResolvedValue(node('node-b'))
    await wrapper.vm.$.setupState.reconnect()
    await flushPromises()
    refuse(moved())
    await late
    expect(wrapper.vm.$.setupState.vncUrl).toContain('node-b.example.test')
    expect(wrapper.vm.$.setupState.error).toBeNull()
    wrapper.unmount()
  })

  it('hands back a held lock when the desktop moves', async () => {
    held.value = true
    const wrapper = await mountWith(vmHost)
    post.mockRejectedValue(moved())
    await wrapper.vm.$.setupState.sendCtrlAltDel()
    expect(release).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it("names the chat with a chat's own host, on controls and on the lock", async () => {
    const wrapper = await mountWith({ ...ownHost, chatId: 'chat-a' })
    await wrapper.vm.$.setupState.sendCtrlAltDel()
    expect(post.mock.calls[0][0]).toContain('/vnc/key?chat_id=chat-a')
    expect(lockScope()).toEqual({ chat_id: 'chat-a' })
    wrapper.unmount()
  })

  it('adds nothing for a general host', async () => {
    const wrapper = await mountWith(ownHost)
    await wrapper.vm.$.setupState.sendCtrlAltDel()
    expect(post.mock.calls[0][0].endsWith('/vnc/key')).toBe(true)
    expect(lockScope()).toEqual({})
    wrapper.unmount()
  })
})
