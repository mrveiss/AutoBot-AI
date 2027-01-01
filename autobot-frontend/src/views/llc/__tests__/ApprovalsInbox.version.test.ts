// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23882: the inbox decides on the version on screen, also with the note form open across a refresh. It offers
// only the decisions the server takes, holds the note to the length the server stores, and reads a decided
// approval back with its note.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { HttpError } from '@autobot/ui'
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
  content_version: 'v1',
}
const NEW = { ...ROW, payload: { name: 'second' }, content_version: 'v2' }
const refusal = (detail: Record<string, unknown>) => new HttpError(409, 'refused', { detail })

async function show() {
  setActivePinia(createPinia())
  const wrapper = mount(ApprovalsInbox, {
    global: { plugins: [i18n], stubs: { StuckFileCleanupPanel: true, WaitingForYou: true } },
  })
  await flushPromises()
  const button = (text: string) => wrapper.findAll('button').find((b) => b.text() === text)!
  return { wrapper, button }
}

beforeEach(() => {
  get.mockReset().mockResolvedValue([ROW])
  post.mockReset().mockResolvedValue({})
})

describe('ApprovalsInbox approval versions (#23882)', () => {
  it('sends the version of the card on screen', async () => {
    const { wrapper, button } = await show()
    await button(en.llc.approvals.approve).trigger('click')
    expect(post).toHaveBeenCalledWith('/api/llc/approvals/a1/decide', { decision: 'approved', content_version: 'v1' })
    wrapper.unmount()
  })

  it('a poll under an open note form keeps the note and holds the decision until the card is read', async () => {
    vi.useFakeTimers()
    const { wrapper, button } = await show()
    await button(en.llc.approvals.reject).trigger('click')
    await wrapper.get('textarea').setValue('not this')
    get.mockResolvedValue([NEW])
    await vi.advanceTimersByTimeAsync(30_000)
    expect(wrapper.get('pre').text()).toContain('second')
    expect(button(en.llc.approvals.confirm).attributes('disabled')).toBeDefined()
    expect(post).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="approval-changed-read"]').trigger('click')
    await button(en.llc.approvals.confirm).trigger('click')
    expect(post).toHaveBeenCalledWith('/api/llc/approvals/a1/decide', { decision: 'rejected', note: 'not this', content_version: 'v2' })
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('a request that runs an action is approved only after its details were opened', async () => {
    get.mockResolvedValue([{ ...ROW, payload: { action: 'wipe' } }])
    const { wrapper, button } = await show()
    expect(wrapper.find('pre').exists()).toBe(false)
    expect(button(en.llc.approvals.approve).attributes('disabled')).toBeDefined()
    expect(button(en.llc.approvals.reject).attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="approval-details-toggle"]').trigger('click')
    expect(button(en.llc.approvals.approve).attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('a note for one card never moves to another whose form was opened meanwhile', async () => {
    get.mockResolvedValue([ROW, { ...ROW, id: 'a2' }])
    let refuse!: (err: unknown) => void
    post.mockReturnValue(new Promise((_resolve, reject) => { refuse = reject }))
    const { wrapper } = await show()
    const cards = () => wrapper.findAll('[data-approval-card]')
    const press = (card: number, text: string) => cards()[card].findAll('button').find((b) => b.text() === text)!.trigger('click')
    await press(0, en.llc.approvals.reject)
    await wrapper.get('textarea').setValue('for the first')
    await press(0, en.llc.approvals.confirm)
    await press(1, en.llc.approvals.reject)
    await wrapper.get('textarea').setValue('for the second')
    refuse(refusal({ message: 'm', content_version: 'v2', approval: NEW }))
    await flushPromises()
    expect(cards()[0].find('textarea').exists()).toBe(false)
    expect((cards()[1].get('textarea').element as HTMLTextAreaElement).value).toBe('for the second')
    wrapper.unmount()
  })

  it('a refused note comes back with its own text, not one typed elsewhere meanwhile', async () => {
    get.mockResolvedValue([ROW, { ...ROW, id: 'a2' }])
    let refuse!: (err: unknown) => void
    post.mockReturnValue(new Promise((_resolve, reject) => { refuse = reject }))
    const { wrapper } = await show()
    const cards = () => wrapper.findAll('[data-approval-card]')
    const press = (card: number, text: string) => cards()[card].findAll('button').find((b) => b.text() === text)!.trigger('click')
    await press(0, en.llc.approvals.reject)
    await wrapper.get('textarea').setValue('for the first')
    await press(0, en.llc.approvals.confirm)
    await press(1, en.llc.approvals.reject)
    await wrapper.get('textarea').setValue('for the second')
    await press(1, en.llc.approvals.cancel)
    refuse(refusal({ message: 'm', content_version: 'v2', approval: NEW }))
    await flushPromises()
    expect((cards()[0].get('textarea').element as HTMLTextAreaElement).value).toBe('for the first')
    wrapper.unmount()
  })

  it('keeps the typed note when the decision fails outright', async () => {
    post.mockRejectedValue(new HttpError(500, 'boom'))
    const { wrapper, button } = await show()
    await button(en.llc.approvals.reject).trigger('click')
    await wrapper.get('textarea').setValue('keep me')
    await button(en.llc.approvals.confirm).trigger('click')
    await flushPromises()
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('keep me')
    expect(post).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('a refused decision shows the new content and sends nothing by itself', async () => {
    post.mockRejectedValue(refusal({ message: 'm', content_version: 'v2', approval: NEW }))
    const { wrapper, button } = await show()
    await button(en.llc.approvals.approve).trigger('click')
    await flushPromises()
    expect(wrapper.get('pre').text()).toContain('second')
    expect(wrapper.text()).toContain(en.approvals.version.changed)
    expect(button(en.llc.approvals.approve).attributes('disabled')).toBeDefined()
    expect(post).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('a decision that needed a version says to reload the page', async () => {
    post.mockRejectedValue(refusal({ message: 'm' }))
    const { wrapper, button } = await show()
    await button(en.llc.approvals.approve).trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="approval-reload"]').text()).toContain(en.approvals.version.reload)
    expect(post).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})

const comment = (id: string, author_type: string, body: string) => ({
  id, approval_id: 'd1', author: 'board-1', author_type, body, created_at: '2026-12-02T00:00:00Z',
})
const DECIDED = {
  ...ROW, id: 'd1', type: 'sprint_close', status: 'rejected', decided_by_agent_id: 'board-1', decided_at: '2026-12-02T00:00:00Z',
  comments: [comment('c1', 'system', 'Status pending -> rejected by board-1.'), comment('c2', 'human', 'too <b>early</b>')],
}
const text = en.llc.approvals

/** The page with the waiting row, and *history* as the answer for the decided ones. */
async function showWith(history: () => Promise<unknown> = () => Promise.resolve([DECIDED])) {
  get.mockImplementation((url: string) => (url.includes('decided=true') ? history() : Promise.resolve([ROW])))
  return show()
}

describe('ApprovalsInbox decisions (#23882)', () => {
  it('offers approve and reject, the two decisions the server takes', async () => {
    const { wrapper } = await showWith()
    const labels = wrapper.findAll('.card-actions button').map((b) => b.text())
    expect(labels).toEqual([text.approve, text.reject])
    wrapper.unmount()
  })

  it('the note stops at the length the server stores and says how much is left', async () => {
    const { wrapper, button } = await showWith()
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
    const { wrapper, button } = await showWith()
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
    const { wrapper, button } = await showWith()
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
    const { wrapper, button } = await showWith(() => Promise.reject(new Error('503')))
    await button(text.tabHistory).trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="approvals-load-error"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="approvals-history-empty"]').exists()).toBe(false)
    await button(text.tabPending).trigger('click')
    expect(wrapper.find('[data-testid="approvals-load-error"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
