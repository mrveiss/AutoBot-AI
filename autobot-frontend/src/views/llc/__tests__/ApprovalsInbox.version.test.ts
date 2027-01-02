// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23882: the inbox decides on the version on screen, also with the note form open across a refresh.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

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
    expect(button(en.llc.approvals.requestChanges).attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="approval-details-toggle"]').trigger('click')
    expect(button(en.llc.approvals.approve).attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('says beside the grey Approve why it waits, and one click there opens the details (#24661)', async () => {
    get.mockResolvedValue([{ ...ROW, payload: { action: 'wipe' } }])
    const { wrapper, button } = await show()
    const approve = () => button(en.llc.approvals.approve)
    const reason = wrapper.get('[data-testid="approval-open-first"]')
    expect(reason.text()).toBe(en.approvals.details.openToApprove)
    expect(approve().attributes('aria-describedby')).toBe(reason.attributes('id'))
    expect(approve().element.nextElementSibling).toBe(reason.element)
    await reason.trigger('click')
    expect(wrapper.find('pre').exists()).toBe(true)
    expect(approve().attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[data-testid="approval-open-first"]').exists()).toBe(false)
    expect(post).not.toHaveBeenCalled()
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

describe('ApprovalsInbox on a refusal that says the request can no longer run (#24664)', () => {
  it('shows the reason on the card and keeps Approve off', async () => {
    post.mockRejectedValue(refusal({ blocked_reason: 'record_gone' }))
    const { wrapper, button } = await show()
    await button(en.llc.approvals.approve).trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="approval-cannot-run"]').text()).toContain(en.approvals.blocked.reasons.record_gone)
    expect(button(en.llc.approvals.approve).attributes('disabled')).toBeDefined()
    expect(button(en.llc.approvals.reject).attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })
})
