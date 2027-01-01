// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23882: the inbox offers only the decisions the server takes, holds the note to the length the server
// stores, and reads a decided approval back with its note.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import en from '@/i18n/locales/en.json'
import { APPROVAL_NOTE_MAX_CHARS } from '@/utils/approvalVersion'

const get = vi.fn()
const post = vi.fn()

vi.mock('vue-router', () => ({ useRoute: () => ({ params: { companyId: 'c1' } }), useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post }) }))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import ApprovalsInbox from '../ApprovalsInbox.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const ROW = {
  id: 'a1', type: 'strategy', status: 'pending', requested_by_agent_id: 'agent-1', decided_by_agent_id: null,
  payload: { name: 'first' }, created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z', decided_at: null,
  content_version: 'v1', comments: [],
}
const comment = (id: string, author_type: string, body: string) => ({
  id, approval_id: 'd1', author: 'board-1', author_type, body, created_at: '2026-12-02T00:00:00Z',
})
const DECIDED = {
  ...ROW, id: 'd1', type: 'sprint_close', status: 'rejected', decided_by_agent_id: 'board-1', decided_at: '2026-12-02T00:00:00Z',
  comments: [comment('c1', 'system', 'Status pending -> rejected by board-1.'), comment('c2', 'human', 'too <b>early</b>')],
}
const text = en.llc.approvals

async function show(history: () => Promise<unknown> = () => Promise.resolve([DECIDED])) {
  setActivePinia(createPinia())
  get.mockImplementation((url: string) => (url.includes('decided=true') ? history() : Promise.resolve([ROW])))
  const wrapper = mount(ApprovalsInbox, {
    global: { plugins: [i18n], stubs: { StuckFileCleanupPanel: true, WaitingForYou: true } },
  })
  await flushPromises()
  const button = (label: string) => wrapper.findAll('button').find((b) => b.text() === label)!
  return { wrapper, button }
}

beforeEach(() => {
  get.mockReset()
  post.mockReset().mockResolvedValue({})
})

describe('ApprovalsInbox decisions (#23882)', () => {
  it('offers approve and reject, the two decisions the server takes', async () => {
    const { wrapper } = await show()
    const labels = wrapper.findAll('.card-actions button').map((b) => b.text())
    expect(labels).toEqual([text.approve, text.reject])
    wrapper.unmount()
  })

  it('the note stops at the length the server stores and says how much is left', async () => {
    const { wrapper, button } = await show()
    await button(text.reject).trigger('click')
    const note = wrapper.get('textarea')
    const said = () => wrapper.get(`[id="${note.attributes('aria-describedby')}"]`).text()
    const left = (count: number) => en.approvals.note.left.replace('{count}', String(count))
    expect(note.attributes('maxlength')).toBe(String(APPROVAL_NOTE_MAX_CHARS))
    expect(said()).toBe(left(APPROVAL_NOTE_MAX_CHARS))
    await note.setValue('later')
    expect(said()).toBe(left(APPROVAL_NOTE_MAX_CHARS - 5))
    expect(wrapper.get('.note-form [role="status"]').text()).toBe('')
    wrapper.unmount()
  })

  it('a full note says so and can still be sent', async () => {
    const { wrapper, button } = await show()
    await button(text.reject).trigger('click')
    const full = 'x'.repeat(APPROVAL_NOTE_MAX_CHARS)
    await wrapper.get('textarea').setValue(full)
    const said = en.approvals.note.full.replace('{count}', String(APPROVAL_NOTE_MAX_CHARS))
    expect(wrapper.get('.note-form [role="status"]').text()).toBe(said)
    await button(text.confirm).trigger('click')
    expect(post).toHaveBeenCalledWith('/api/llc/approvals/a1/decide', { decision: 'rejected', note: full, content_version: 'v1' })
    wrapper.unmount()
  })

  it('reads a decided approval back with its decision, its decider and the note, as plain text', async () => {
    const { wrapper, button } = await show()
    expect(get).toHaveBeenCalledTimes(1)
    await button(text.tabHistory).trigger('click')
    await flushPromises()
    expect(get).toHaveBeenLastCalledWith(expect.stringContaining('/api/llc/approvals?company_id=c1&decided=true'))
    const card = wrapper.get('.history-card')
    expect(card.get('.status-badge').text()).toBe(text.statusRejected)
    expect(card.text()).toContain(text.decidedBy.replace('{id}', 'board-1'))
    const notes = card.findAll('[data-testid="approval-note"]').map((n) => n.text())
    expect(notes).toEqual([en.approvals.note.shown.replace('{note}', 'too <b>early</b>')])
    expect(wrapper.findAll('.inbox-filters option').map((o) => o.attributes('value'))).toEqual(['', 'sprint_close', '', 'approved', 'rejected'])
    wrapper.unmount()
  })

  it('a history that cannot be read shows the error, not an empty history', async () => {
    const { wrapper, button } = await show(() => Promise.reject(new Error('503')))
    await button(text.tabHistory).trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="approvals-load-error"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="approvals-history-empty"]').exists()).toBe(false)
    await button(text.tabPending).trigger('click')
    expect(wrapper.find('[data-testid="approvals-load-error"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
