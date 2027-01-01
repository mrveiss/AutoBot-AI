// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises, RouterLinkStub } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import MCPTool from './MCPTool.vue'
import en from '@/locales/en.json'

/** Per-bridge Enable/Disable/Reload controls on the bridges tab (#22613). */

const api = vi.hoisted(() => ({
  getMCPBridges: vi.fn(),
  getMCPTools: vi.fn(),
  getMCPHealth: vi.fn(),
  getMCPStats: vi.fn(),
  enableMCPBridge: vi.fn(),
  disableMCPBridge: vi.fn(),
  reloadMCPBridge: vi.fn(),
}))

vi.mock('@/composables/useAutobotApi', () => ({ useAutobotApi: () => api }))

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })

const bridge = (name: string, enabled: boolean) => ({
  name,
  description: `${name} bridge`,
  status: enabled ? 'healthy' : 'unavailable',
  enabled,
  tool_count: 1,
  features: [],
  endpoint: `/mcp/${name}`,
})

async function mountTool(bridges = [bridge('alpha', true), bridge('beta', false)]) {
  api.getMCPBridges.mockResolvedValue(bridges)
  const wrapper = mount(MCPTool, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

function cards(wrapper: Awaited<ReturnType<typeof mountTool>>) {
  return wrapper.findAll('.lg\\:grid-cols-2 > div')
}

function buttonsOf(wrapper: Awaited<ReturnType<typeof mountTool>>, card: number): string[] {
  return cards(wrapper)[card].findAll('button').map(b => b.text())
}

describe('MCPTool bridge controls', () => {
  beforeEach(() => {
    Object.values(api).forEach(fn => fn.mockReset())
    api.getMCPTools.mockResolvedValue([])
    api.getMCPHealth.mockResolvedValue({ status: 'healthy', checks: [], timestamp: '' })
    api.getMCPStats.mockResolvedValue({ total_tools: 0, total_bridges: 2, healthy_bridges: 1 })
    api.enableMCPBridge.mockResolvedValue({})
    api.disableMCPBridge.mockResolvedValue({})
    api.reloadMCPBridge.mockResolvedValue({})
  })

  it('offers Disable and Reload for an enabled bridge, Enable and Reload for a disabled one', async () => {
    const wrapper = await mountTool()
    expect(buttonsOf(wrapper, 0)).toEqual(['Disable', 'Reload'])
    expect(buttonsOf(wrapper, 1)).toEqual(['Enable', 'Reload'])
    wrapper.unmount()
  })

  it.each([
    ['Disable', 0, 'disableMCPBridge', 'alpha'],
    ['Enable', 1, 'enableMCPBridge', 'beta'],
    ['Reload', 0, 'reloadMCPBridge', 'alpha'],
  ])('%s calls the composable once and re-reads the bridge list', async (label, card, call, name) => {
    const wrapper = await mountTool()
    api.getMCPBridges.mockClear()
    const button = cards(wrapper)[card].findAll('button').find(b => b.text() === label)
    await button!.trigger('click')
    await flushPromises()
    expect(api[call as keyof typeof api]).toHaveBeenCalledExactlyOnceWith(name)
    expect(api.getMCPBridges).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('shows the failure and re-enables the buttons when an action rejects', async () => {
    const wrapper = await mountTool()
    api.disableMCPBridge.mockRejectedValue(new Error('boom'))
    await cards(wrapper)[0].findAll('button')[0].trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Could not update bridge alpha: boom')
    expect(cards(wrapper)[0].findAll('button').every(b => b.attributes('disabled') === undefined)).toBe(true)
    wrapper.unmount()
  })

  it('keeps the newest bridge list when an older read resolves after it', async () => {
    const wrapper = await mountTool()
    let resolveOlder: (v: unknown[]) => void = () => {}
    api.getMCPBridges
      .mockReturnValueOnce(new Promise<unknown[]>(res => { resolveOlder = res }))
      .mockResolvedValueOnce([bridge('newer', true)])
    const reload = (card: number) => cards(wrapper)[card].findAll('button').find(b => b.text() === 'Reload')!
    await reload(0).trigger('click') // its list read is the older one and stays pending
    await flushPromises()
    await reload(1).trigger('click') // a second action's read is newer and resolves first
    await flushPromises()
    resolveOlder([bridge('older', true)])
    await flushPromises()
    expect(wrapper.text()).toContain('newer bridge')
    expect(wrapper.text()).not.toContain('older bridge')
    wrapper.unmount()
  })

  it('says the list could not be refreshed when the action worked but the read-back failed', async () => {
    const wrapper = await mountTool()
    api.getMCPBridges.mockRejectedValueOnce(new Error('down'))
    const reload = cards(wrapper)[0].findAll('button').find(b => b.text() === 'Reload')!
    await reload.trigger('click')
    await flushPromises()
    expect(api.reloadMCPBridge).toHaveBeenCalledWith('alpha')
    expect(wrapper.text()).toContain('alpha was updated, but the bridge list could not be refreshed')
    wrapper.unmount()
  })
})

describe('MCPTool and the external servers (#17814)', () => {
  it('links to the settings screen that manages external MCP servers', () => {
    api.getMCPBridges.mockResolvedValue([])
    api.getMCPTools.mockResolvedValue([])
    api.getMCPHealth.mockResolvedValue({ status: 'healthy', checks: [], timestamp: '' })
    api.getMCPStats.mockResolvedValue({ total_tools: 0, total_bridges: 0, healthy_bridges: 0 })
    const wrapper = mount(MCPTool, { global: { plugins: [i18n], stubs: { RouterLink: RouterLinkStub } } })
    const link = wrapper.findComponent(RouterLinkStub)
    expect(link.props('to')).toBe('/settings/admin/mcp-servers')
    expect(link.text()).toBe(en.tools.admin.mCPTool.externalServersLink)
    wrapper.unmount()
  })
})
