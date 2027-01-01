// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #17814: the external MCP servers page in the SLM. It reads and writes the main backend's
// /mcp/external_servers, never shows a stored credential, and says when a call failed.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, RouterLinkStub, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseModal, HttpError } from '@autobot/ui'
import en from '@/locales/en.json'
import { backendClient } from '@/testing/mockAutobotBackendClient'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

import McpServersSettings from './McpServersSettings.vue'

const L = en.settings.mcpServers
const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const SERVER = {
  server_id: 'srv 1', name: 'Docs', transport: 'sse', enabled: true, owner_id: 'u1', created_at: '2026-01-01T00:00:00Z',
  command: null, url: 'example.test/mcp', auth_type: 'BearerAuth', allowed_roles: ['admin'], has_credential: true,
}
const TYPED = 'x'.repeat(12)
let wrapper: VueWrapper

async function open() {
  wrapper = mount(McpServersSettings, {
    global: { plugins: [i18n], stubs: { teleport: true, RouterLink: RouterLinkStub } },
  })
  await flushPromises()
}
const at = (id: string) => wrapper.find(`[data-testid="${id}"]`)
const field = (name: string) => wrapper.find<HTMLInputElement>(`[name="${name}"]`)
async function submit() {
  await wrapper.get('#mcp-server-form').trigger('submit')
  await flushPromises()
}

describe('McpServersSettings (#17814)', () => {
  beforeEach(() => {
    backendClient.get.mockResolvedValue({ servers: [SERVER] })
  })
  afterEach(() => wrapper.unmount())

  it('lists the servers with whether a credential is stored, and links to the built-in bridges', async () => {
    await open()
    expect(backendClient.get).toHaveBeenCalledWith('/mcp/external_servers')
    for (const text of ['Docs', L.transportSse, 'example.test/mcp', L.credentialSet, 'admin', L.statusEnabled]) {
      expect(wrapper.text()).toContain(text)
    }
    expect(wrapper.findComponent(RouterLinkStub).props('to')).toBe('/tools/mcp')
  })

  it('a list that cannot be read is an error, not an empty list', async () => {
    backendClient.get.mockRejectedValue(HttpError.withDetail(503, 'Service Unavailable', 'store is down'))
    await open()
    await vi.waitFor(() => expect(at('mcp-servers-failed').text()).toContain('store is down'))
    expect(wrapper.text()).not.toContain(L.empty)
  })

  it('opens on the servers and reads the tokens only when their tab is opened', async () => {
    backendClient.get.mockImplementation(async (path: string) =>
      path === '/mcp/tokens' ? { tokens: [], count: 0 } : { servers: [] },
    )
    await open()
    expect(wrapper.text()).toContain(L.empty)
    expect(at('mcp-server-new').exists()).toBe(true)
    expect(backendClient.get).not.toHaveBeenCalledWith('/mcp/tokens')

    await wrapper.findAll('[role="tab"]')[1].trigger('click')
    await flushPromises()
    expect(backendClient.get).toHaveBeenCalledWith('/mcp/tokens')
    expect(wrapper.text()).toContain(L.tokens.empty)
    expect(wrapper.text()).not.toContain(L.newServer)
  })

  it.each([
    ['ApiKeyAuth', { key: TYPED }, { key: TYPED, header: 'X-Api-Key' }],
    ['BasicAuth', { username: 'svc', password: TYPED }, { username: 'svc', password: TYPED }],
  ])('sends the %s credential in the shape the backend reads', async (authType, typed, credentials) => {
    backendClient.post.mockResolvedValue(SERVER)
    await open()
    await at('mcp-server-new').trigger('click')
    await field('name').setValue('New')
    await field('command').setValue('npx server')
    await field('auth_type').setValue(authType)
    for (const [name, value] of Object.entries(typed)) {
      await field(name).setValue(value)
    }
    await submit()

    expect(backendClient.post).toHaveBeenCalledWith(
      '/mcp/external_servers',
      expect.objectContaining({ auth_type: authType, credentials }),
    )
  })

  it('cannot be closed while the delete is running, so its failure is seen where it belongs', async () => {
    let fail: (err: unknown) => void = () => undefined
    backendClient.delete.mockImplementation(() => new Promise((_resolve, reject) => { fail = reject }))
    await open()
    await at('mcp-server-delete').trigger('click')
    await at('mcp-server-delete-confirm').trigger('click')

    expect(at('mcp-server-delete-cancel').attributes('disabled')).toBeDefined()
    const dialog = wrapper.findAllComponents(BaseModal).find((m) => m.props('title') === L.deleteTitle)
    expect(dialog?.props('locked')).toBe(true)

    fail(HttpError.withDetail(500, 'Error', 'could not revoke'))
    await flushPromises()
    await vi.waitFor(() => expect(at('mcp-server-delete-failed').text()).toContain('could not revoke'))
    expect(at('mcp-server-delete-cancel').attributes('disabled')).toBeUndefined()
  })

  it('creates a server with the credential that was typed, and drops it when the dialog closes', async () => {
    backendClient.post.mockResolvedValue(SERVER)
    await open()
    await at('mcp-server-new').trigger('click')
    await field('name').setValue('New')
    await field('command').setValue('npx server')
    await field('auth_type').setValue('BearerAuth')
    await field('token').setValue(TYPED)
    await submit()

    expect(backendClient.post).toHaveBeenCalledWith('/mcp/external_servers', expect.objectContaining({
      name: 'New', transport: 'stdio', command: 'npx server', auth_type: 'BearerAuth', credentials: { token: TYPED },
      allowed_roles: ['admin'], enabled: true,
    }))
    await at('mcp-server-new').trigger('click')
    await field('auth_type').setValue('BearerAuth')
    expect(field('token').element.value).toBe('')
  })

  it('an edit that leaves authentication at none sends no credential, so the stored one stays', async () => {
    backendClient.put.mockResolvedValue(SERVER)
    await open()
    await at('mcp-server-edit').trigger('click')
    expect(field('auth_type').element.value).toBe('')
    await field('name').setValue('Docs 2')
    await submit()

    const [path, body] = backendClient.put.mock.calls[0]
    expect(path).toBe('/mcp/external_servers/srv%201')
    expect(body).toMatchObject({ name: 'Docs 2', url: 'example.test/mcp' })
    expect(JSON.parse(JSON.stringify(body))).not.toHaveProperty('credentials')
    expect(JSON.parse(JSON.stringify(body))).not.toHaveProperty('auth_type')
  })

  it('says why the server refused a save and keeps the dialog', async () => {
    backendClient.post.mockRejectedValue(HttpError.withDetail(422, 'Unprocessable', 'launcher not allowed'))
    await open()
    await at('mcp-server-new').trigger('click')
    await field('name').setValue('New')
    await submit()
    await vi.waitFor(() => expect(at('mcp-server-save-failed').text()).toContain('launcher not allowed'))
    expect(field('name').element.value).toBe('New')
  })

  it('deletes only after the confirmation, and says when the delete failed', async () => {
    backendClient.delete.mockRejectedValueOnce(HttpError.withDetail(500, 'Error', 'could not revoke'))
    await open()
    await at('mcp-server-delete').trigger('click')
    expect(backendClient.delete).not.toHaveBeenCalled()
    await at('mcp-server-delete-confirm').trigger('click')
    await flushPromises()
    await vi.waitFor(() => expect(at('mcp-server-delete-failed').text()).toContain('could not revoke'))

    backendClient.delete.mockResolvedValue(undefined)
    await at('mcp-server-delete-confirm').trigger('click')
    await flushPromises()
    expect(backendClient.delete).toHaveBeenLastCalledWith('/mcp/external_servers/srv%201')
    expect(at('mcp-server-delete-confirm').exists()).toBe(false)
  })
})
