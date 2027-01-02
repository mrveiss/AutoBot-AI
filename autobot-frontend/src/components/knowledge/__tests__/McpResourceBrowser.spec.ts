// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * McpResourceBrowser reads the reply the MCP bridges send: `content` at the top level of a read, `mime_type` on a
 * listed resource.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const { get, post, call } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), call: vi.fn() }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post, call }) }))
const subscribe = vi.hoisted(() => vi.fn(() => () => undefined))
vi.mock('@/composables/useEventBus', () => ({ useEventBus: () => ({ subscribe }) }))

import McpResourceBrowser from '../McpResourceBrowser.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })
const resource = { uri: 'git://repo/commit/abc', name: 'Commit abc', mime_type: 'text/x-git-commit' }

async function open(reply: unknown) {
  post.mockResolvedValue(reply)
  call.mockResolvedValue(reply) // the subscription (#24551)
  const wrapper = mount(McpResourceBrowser, {
    global: { plugins: [i18n], stubs: { BaseModal: { template: '<div><slot /></div>' } } },
  })
  await flushPromises()
  await wrapper.get('.resource-item').trigger('click')
  await flushPromises()
  return wrapper
}

describe('McpResourceBrowser', () => {
  beforeEach(() => {
    get.mockImplementation(async (url: string) => ({
      success: true,
      resources: url.startsWith('/api/git/') ? [resource] : [],
    }))
  })

  it('shows the content and the type the bridge sends', async () => {
    const w = await open({ success: true, uri: resource.uri, content: 'the diff', mime_type: resource.mime_type, size_bytes: 8 })
    expect(post).toHaveBeenCalledWith('/api/git/mcp/resources/read', { uri: resource.uri })
    expect(w.get('.content-text').text()).toBe('the diff')
    expect(w.get('.mime-badge').text()).toBe('text/x-git-commit')
  })

  it('says there is no content for an empty resource', async () => {
    const w = await open({ success: true, content: '' })
    expect(w.get('.content-text').text()).toBe('No content available')
  })

  it('shows a refused read as an error, not as empty content', async () => {
    const w = await open({ success: false, error: 'Document not found' })
    expect(w.get('.error-content').text()).toContain('The resource content could not be loaded.')
    expect(w.find('.content-text').exists()).toBe(false)
  })
})

describe('McpResourceBrowser after a change (#24551)', () => {
  it('offers to load the open resource again, and loads it', async () => {
    subscribe.mockClear()
    get.mockImplementation(async (url: string) => ({ success: true, resources: url.startsWith('/api/git/') ? [resource] : [] }))
    const w = await open({ success: true, content: 'old', channel: 'mcp:resource:abc' })
    expect(w.find('[data-testid="resource-changed"]').exists()).toBe(false)
    expect(call).toHaveBeenCalledWith('post', '/api/git/mcp/resources/subscribe', {
      body: { uri: resource.uri, session_id: expect.any(String) },
    })

    const onEvent = (subscribe.mock.calls[0] as unknown[])[1] as () => void
    onEvent()
    await flushPromises()
    expect(w.get('[data-testid="resource-changed"]').text()).toContain(en.knowledge.mcpResources.changed)

    post.mockResolvedValue({ success: true, content: 'new' })
    await w.get('[data-testid="resource-reload"]').trigger('click')
    await flushPromises()

    expect(w.get('.content-text').text()).toBe('new')
    expect(w.find('[data-testid="resource-changed"]').exists()).toBe(false)
  })
})
