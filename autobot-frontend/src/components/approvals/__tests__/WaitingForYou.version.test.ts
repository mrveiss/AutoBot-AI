// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23882: a decision names the version on screen; a row replaced or refused waits to be read again.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const post = vi.fn()

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post }) }))
vi.mock('@/services/LiveEventService', () => ({ default: { subscribe: () => vi.fn(), onResync: () => vi.fn() } }))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import WaitingForYou from '../WaitingForYou.vue'
import { useApprovalGatesStore } from '@/stores/useApprovalGatesStore'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const ROW = { id: 'a1', title: 'Run it', description: 'first text', status: 'pending', approval_type: 'workflow_gate', content_version: 'v1' }
const NEW = { ...ROW, description: 'second text', content_version: 'v2' }

async function show(attachTo?: HTMLElement) {
  setActivePinia(createPinia())
  const store = useApprovalGatesStore()
  await store.load()
  const wrapper = mount(WaitingForYou, { attachTo, global: { plugins: [i18n] } })
  await flushPromises()
  const approve = () => wrapper.findAll('button').find((b) => b.text() === en.approvals.envelope.approve)!
  return { wrapper, store, approve }
}

beforeEach(() => {
  get.mockReset().mockResolvedValue([ROW])
  post.mockReset().mockResolvedValue({})
})

describe('WaitingForYou approval versions (#23882)', () => {
  it('sends the version of the row on screen', async () => {
    const { approve } = await show()
    await approve().trigger('click')
    expect(post).toHaveBeenCalledWith('/api/approval-gates/a1/approve', { content_version: 'v1' })
  })

  it('a background refresh that replaces the row disables the buttons until it is read', async () => {
    const { wrapper, store, approve } = await show()
    get.mockResolvedValue([NEW])
    await store.load()
    await flushPromises()
    expect(wrapper.text()).toContain('second text')
    const notice = wrapper.get('[data-testid="approval-changed"]').text()
    expect(notice).toContain(en.approvals.version.changed)
    expect(notice).toContain('description')
    expect(approve().attributes('disabled')).toBeDefined()
    expect(post).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="approval-changed-read"]').trigger('click')
    await approve().trigger('click')
    expect(post).toHaveBeenCalledWith('/api/approval-gates/a1/approve', { content_version: 'v2' })
  })

  it('an ordinary row keeps its details closed and Approve available', async () => {
    const { wrapper, approve } = await show()
    expect(wrapper.find('pre').exists()).toBe(false)
    expect(approve().attributes('disabled')).toBeUndefined()
  })

  it('a row that runs an action is approved only after its details were opened', async () => {
    get.mockResolvedValue([{ ...ROW, context: { action: 'wipe', target: '<b>x</b>' } }])
    const { wrapper, approve } = await show()
    expect(approve().attributes('disabled')).toBeDefined()
    const reject = wrapper.findAll('button').find((b) => b.text() === en.approvals.envelope.reject)!
    expect(reject.attributes('disabled')).toBeUndefined()
    await wrapper.get('[data-testid="approval-details-toggle"]').trigger('click')
    expect(wrapper.get('pre').text()).toContain('<b>x</b>')
    expect(wrapper.find('pre b').exists()).toBe(false)
    expect(approve().attributes('disabled')).toBeUndefined()
  })

  it('says beside the grey Approve why it waits, and one click there opens the details (#24661)', async () => {
    get.mockResolvedValue([{ ...ROW, context: { action: 'wipe' } }])
    const { wrapper, approve } = await show()
    const reason = wrapper.get('[data-testid="approval-open-first"]')
    expect(reason.text()).toBe(en.approvals.details.openToApprove)
    expect(approve().attributes('aria-describedby')).toBe(reason.attributes('id'))
    expect(approve().element.previousElementSibling).toBe(reason.element)
    await reason.trigger('click')
    expect(wrapper.find('pre').exists()).toBe(true)
    expect(approve().attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[data-testid="approval-open-first"]').exists()).toBe(false)
    expect(post).not.toHaveBeenCalled()
  })

  it('a change in context opens the details and names the field', async () => {
    get.mockResolvedValue([{ ...ROW, context: { target: 'one' } }])
    const { wrapper, store } = await show()
    get.mockResolvedValue([{ ...ROW, context: { target: 'two' }, content_version: 'v2' }])
    await store.load()
    await flushPromises()
    expect(wrapper.get('pre').text()).toContain('two')
    expect(wrapper.get('[data-testid="approval-changed-fields"]').text()).toContain('context.target')
  })

  it('without versions a changed text is still noticed, and an unchanged row is not', async () => {
    const bare = { ...ROW, content_version: undefined, context: { plan: { a: 1, b: 2 } } }
    get.mockResolvedValue([bare])
    const { wrapper, store } = await show()
    get.mockResolvedValue([{ ...bare, context: { plan: { b: 2, a: 1 } }, updated_at: 'later', comments: [{ text: 'x' }] }])
    await store.load()
    await flushPromises()
    expect(wrapper.find('[data-testid="approval-changed"]').exists()).toBe(false)
    get.mockResolvedValue([{ ...bare, description: 'second text' }])
    await store.load()
    await flushPromises()
    expect(wrapper.find('[data-testid="approval-changed"]').exists()).toBe(true)
  })

  it('a version appearing on the same content is not a change, and is the one sent', async () => {
    get.mockResolvedValue([{ ...ROW, content_version: undefined }])
    const { wrapper, store, approve } = await show()
    get.mockResolvedValue([ROW])
    await store.load()
    await flushPromises()
    expect(wrapper.find('[data-testid="approval-changed"]').exists()).toBe(false)
    await approve().trigger('click')
    expect(post).toHaveBeenCalledWith('/api/approval-gates/a1/approve', { content_version: 'v1' })
  })

  it('focus moves to the card once the new version has been read', async () => {
    const { wrapper, store } = await show(document.body)
    get.mockResolvedValue([NEW])
    await store.load()
    await flushPromises()
    await wrapper.get('[data-testid="approval-changed-read"]').trigger('click')
    await flushPromises()
    expect(document.activeElement).toBe(wrapper.get('[data-approval-card]').element)
    wrapper.unmount()
  })

  it('a refused decision shows the new content and sends nothing by itself', async () => {
    post.mockRejectedValue(new HttpError(409, 'changed', { detail: { message: 'm', content_version: 'v2', approval: NEW } }))
    const { wrapper, approve } = await show(document.body)
    await approve().trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('second text')
    expect(wrapper.text()).toContain(en.approvals.version.changed)
    expect(post).toHaveBeenCalledTimes(1)
    expect(document.activeElement).toBe(wrapper.get('[data-approval-card]').element)
    wrapper.unmount()
  })

  it('a decision that needed a version says to reload the page', async () => {
    post.mockRejectedValue(new HttpError(409, 'reload', { detail: { message: 'm' } }))
    const { wrapper, approve } = await show()
    await approve().trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="approval-reload"]').text()).toContain(en.approvals.version.reload)
    expect(post).toHaveBeenCalledTimes(1)
  })
})

describe('WaitingForYou when the list cannot be read (#20487)', () => {
  const down = () => get.mockRejectedValue(new HttpError(500, 'boom'))
  const button = (wrapper: Awaited<ReturnType<typeof show>>['wrapper'], label: string) =>
    wrapper.findAll('button').find((b) => b.text() === label)!

  it('says so on a failed first read and offers to try again, instead of an empty page', async () => {
    down()
    const { wrapper } = await show()
    const alert = wrapper.get('[data-testid="waiting-load-error"]')
    expect(alert.text()).toContain(en.approvals.inbox.loadFailed)
    expect(alert.text()).toContain(en.common.retry)
    expect(wrapper.find('#waiting-blocked-reason').exists()).toBe(false)
  })

  it('keeps the rows readable after a failed re-read and blocks both decisions, naming why', async () => {
    const { wrapper, store } = await show()
    down()
    await store.load()
    await flushPromises()
    expect(wrapper.text()).toContain('first text')
    for (const label of [en.approvals.envelope.approve, en.approvals.envelope.reject]) {
      expect(button(wrapper, label).attributes('disabled')).toBeDefined()
      expect(button(wrapper, label).attributes('aria-describedby')).toBe('waiting-blocked-reason')
    }
    expect(wrapper.get('#waiting-blocked-reason').text()).toBe(en.approvals.inbox.blocked)
  })

  it('brings everything back once trying again succeeds', async () => {
    const { wrapper, store } = await show()
    down()
    await store.load()
    await flushPromises()
    get.mockResolvedValue([ROW])
    await button(wrapper, en.common.retry).trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="waiting-load-error"]').exists()).toBe(false)
    expect(wrapper.find('#waiting-blocked-reason').exists()).toBe(false)
    expect(button(wrapper, en.approvals.envelope.approve).attributes('disabled')).toBeUndefined()
    expect(button(wrapper, en.approvals.envelope.reject).attributes('disabled')).toBeUndefined()
  })
})

describe('WaitingForYou on a request that can no longer be carried out (#24664)', () => {
  const ROWS = [{ ...ROW, context: { action: 'wipe' } }]

  it('asks again when the list is read again, and a repaired cause lifts the block', async () => {
    let reason: string | null = 'collection_gone'
    get.mockImplementation((url: string) => Promise.resolve(url.includes('/runnability') ? { blocked_reason: reason } : ROWS))
    const { wrapper, store, approve } = await show()
    await wrapper.get('[data-testid="approval-details-toggle"]').trigger('click')
    await flushPromises()
    expect(approve().attributes('disabled')).toBeDefined()
    reason = null
    await store.load()
    await flushPromises()
    expect(wrapper.find('[data-testid="approval-cannot-run"]').exists()).toBe(false)
    expect(approve().attributes('disabled')).toBeUndefined()
  })

  it('says so with the reason once opened, keeps Approve off and leaves Reject usable', async () => {
    get.mockImplementation((url: string) =>
      Promise.resolve(url.includes('/runnability') ? { blocked_reason: 'collection_gone' } : ROWS),
    )
    const { wrapper, approve } = await show()
    await wrapper.get('[data-testid="approval-details-toggle"]').trigger('click')
    await flushPromises()
    const cannot = wrapper.get('[data-testid="approval-cannot-run"]')
    expect(cannot.text()).toContain(en.approvals.blocked.reasons.collection_gone)
    expect(approve().attributes('disabled')).toBeDefined()
    expect(approve().attributes('aria-describedby')).toBe('waiting-cannot-a1')
    const reject = wrapper.findAll('button').find((b) => b.text() === en.approvals.envelope.reject)!
    expect(reject.attributes('disabled')).toBeUndefined()
  })
})
