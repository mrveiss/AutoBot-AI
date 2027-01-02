// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Tests for AdminCleanupProposalsView.vue (#20567): status with counts, propose -> review queue.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const { mockGet, mockPost } = vi.hoisted(() => ({ mockGet: vi.fn(), mockPost: vi.fn() }))
const httpError = (status: number) => Object.assign(new Error(`HTTP ${status}`), { status, isHttpError: true })

vi.mock('@/utils/ApiClient', () => ({ default: { get: mockGet, post: mockPost } }))
// The ui kit barrel pulls reka-ui; only the button, card, alert and input are used here.
vi.mock('@autobot/ui', () => ({
  log: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
  createLogger: () => ({ debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }),
  BaseButton: {
    props: ['disabled'],
    template: '<button :disabled="disabled"><slot /></button>',
  },
  BaseCard: { props: ['title', 'subtitle'], template: '<section><h2>{{ title }}</h2><p>{{ subtitle }}</p><slot /></section>' },
  BaseAlert: { props: ['message'], template: '<p>{{ message }}</p>' },
  BaseInput: { props: ['modelValue'], template: '<input :value="modelValue" />' },
  PageHeader: { template: '<header />' },
  isHttpError: (e: unknown) => !!(e as { isHttpError?: boolean })?.isHttpError,
}))
vi.mock('@/stores/useLlcCompanyStore', () => ({ useLlcCompanyStore: () => ({ selectedCompanyId: '' }) }))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

import AdminCleanupProposalsView from '../AdminCleanupProposalsView.vue'

function mountView() {
  return mount(AdminCleanupProposalsView, {
    global: { plugins: [i18n], stubs: { RouterLink: { template: '<a><slot /></a>' } } },
  })
}

describe('AdminCleanupProposalsView.vue', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockGet.mockImplementation(async (url: string) => {
      if (url.endsWith('org-tier-column')) return { present: false }
      if (url.endsWith('log-env-override-purge/scan')) {
        return { files: [{ name: 'backend.log.1', matches: 3 }], total_matches: 3, skipped: [], out_of_scope: [] }
      }
      return { count: 2, detail: 'two things', refused: null }
    })
  })

  it('shows a count per cleanup and disables Propose when there is nothing to do', async () => {
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('Found: 2.')
    const buttons = wrapper.findAll('button')
    expect(buttons).toHaveLength(4)
    expect(buttons[1].attributes('disabled')).toBeDefined()
  })

  it('the log-purge card counts matched lines and proposes through its own requests route', async () => {
    mockPost.mockResolvedValue({ approval_id: 'a2', status: 'pending', action: 'log_env_override_purge' })
    const wrapper = mountView()
    await flushPromises()
    expect(mockGet).toHaveBeenCalledWith('/api/admin/log-env-override-purge/scan')
    expect(wrapper.get('[data-testid="cleanup-logEnvOverrides"]').text()).toContain('Found: 3.')
    await wrapper.findAll('button')[2].trigger('click')
    await flushPromises()
    expect(mockPost).toHaveBeenCalledWith('/api/admin/log-env-override-purge/requests')
  })

  it('the client-token card counts the older tokens and proposes through its own requests route (#22818)', async () => {
    mockPost.mockResolvedValue({ approval_id: 'a3', status: 'pending', action: 'mcp_tokens_rekey' })
    const wrapper = mountView()
    await flushPromises()
    expect(mockGet).toHaveBeenCalledWith('/api/mcp/token-rekey')
    const card = wrapper.get('[data-testid="cleanup-mcpTokens"]')
    expect(card.text()).toContain('Found: 2.')
    await card.get('button').trigger('click')
    await flushPromises()
    expect(mockPost).toHaveBeenCalledWith('/api/mcp/token-rekey/requests')
    expect(card.text()).toContain(en.admin.cleanup.proposed)
  })

  it('proposing reports the review queue and calls the requests route', async () => {
    mockPost.mockResolvedValue({ approval_id: 'a1', status: 'pending', action: 'x' })
    const wrapper = mountView()
    await flushPromises()
    await wrapper.findAll('button')[0].trigger('click')
    await flushPromises()
    expect(mockPost).toHaveBeenCalledWith('/api/admin/env-copies-cleanup/requests')
    expect(wrapper.text()).toContain('review queue')
  })

  it('a refused POST shows a localised reason, not the server text, and re-enables the button', async () => {
    mockPost.mockRejectedValue(Object.assign(httpError(409), { detail: 'RAW-SERVER-ENGLISH' }))
    const wrapper = mountView()
    await flushPromises()
    const button = wrapper.findAll('button')[0]
    await button.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(en.admin.cleanup.proposeRefused)
    expect(wrapper.text()).not.toContain('RAW-SERVER-ENGLISH')
    expect(button.attributes('disabled')).toBeUndefined()
  })

  it('a forbidden POST and an unexpected failure each get their own localised message', async () => {
    mockPost.mockRejectedValueOnce(httpError(403))
    const wrapper = mountView()
    await flushPromises()
    await wrapper.findAll('button')[0].trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(en.admin.cleanup.proposeForbidden)
    mockPost.mockRejectedValueOnce(new Error('boom'))
    await wrapper.findAll('button')[0].trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(en.admin.cleanup.proposeFailed)
  })

  it('a refused plan omits the count and shows the localised refusal', async () => {
    mockGet.mockImplementation(async () => ({ count: 0, detail: 'RAW-REFUSAL', refused: 'RAW-REFUSAL' }))
    const wrapper = mountView()
    await flushPromises()
    const card = wrapper.get('[data-testid="cleanup-envCopies"]').text()
    expect(card).toContain(en.admin.cleanup.refused)
    expect(card).not.toContain('Found: 0')
    expect(card).not.toContain('RAW-REFUSAL')
  })

  it('links the duplicated credentials card to the Secrets page and offers no propose action there (#17850)', async () => {
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('Duplicated stored credentials')
    expect(wrapper.text()).toContain('Review them on the Secrets page')
    expect(wrapper.get('[data-testid="cleanup-secretDuplicates"]').findAll('button')).toHaveLength(0)
    expect(wrapper.findAll('button')).toHaveLength(4) // only the four decided cleanups propose here
    expect(mockGet.mock.calls.some(([url]) => String(url).includes('secret-duplicates'))).toBe(false)
  })
})
