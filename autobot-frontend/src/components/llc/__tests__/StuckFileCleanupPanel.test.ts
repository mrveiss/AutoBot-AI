// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #20234: a person can see, approve and reject a pending removal proposal, and reset a stuck file.
// #20988: the proposals come from the shared approvals store, which follows the live events.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const post = vi.fn()
type Handler = (event: { event_type: string }) => void
const live = vi.hoisted(() => ({ handler: null as Handler | null }))

vi.mock('@/services/LiveEventService', () => ({
  default: { subscribe: (_channel: string, cb: Handler) => { live.handler = cb; return () => {} } },
}))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post }) }))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import { useApprovalGatesStore } from '@/stores/useApprovalGatesStore'
import Panel from '../StuckFileCleanupPanel.vue'
import WaitingForYou from '@/components/approvals/WaitingForYou.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const STATUS = {
  stuck_cleanup_files: 1,
  stuck_cleanup_bytes: 5,
  stuck_cleanup: [{ file_id: 'f1', file_size: 5, failed_attempts: 3, last_reason: 'outside' }],
}
const PROPOSALS = [
  { id: 'a1', title: 'Remove deleted conversation file: a.txt', description: 'd', approval_type: 'destructive_action' },
  { id: 'a2', title: 'Something else', description: 'd', approval_type: 'tool_use' },
]

async function mountPanel() {
  const wrapper = mount(Panel, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  setActivePinia(createPinia())
  live.handler = null
  get.mockReset()
  post.mockReset()
  post.mockResolvedValue({})
  get.mockImplementation((url: string) =>
    Promise.resolve(url.includes('/approval-gates/pending') ? PROPOSALS : STATUS)
  )
})

describe('StuckFileCleanupPanel (#20234)', () => {
  it('lists only destructive-action proposals and approves one through the existing route', async () => {
    const wrapper = await mountPanel()
    const rows = wrapper.findAll('[data-testid="removal-proposals"] li')
    expect(rows).toHaveLength(1)
    await wrapper.get('[data-testid="approval-details-toggle"]').trigger('click')
    await rows[0].findAll('button')[0].trigger('click')
    expect(post).toHaveBeenCalledWith('/api/approval-gates/a1/approve', {})
  })

  it('rejects through the existing route', async () => {
    const wrapper = await mountPanel()
    await wrapper.findAll('[data-testid="removal-proposals"] li')[0].findAll('button')[1].trigger('click')
    expect(post).toHaveBeenCalledWith('/api/approval-gates/a1/reject', {})
  })

  it('resets a stuck file', async () => {
    const wrapper = await mountPanel()
    await wrapper.find('[data-testid="stuck-files"] button').trigger('click')
    expect(post).toHaveBeenCalledWith('/api/conversation-files/cleanup/f1/reset', {})
  })

  it.each([401, 403])('hides the panel and never asks for proposals on HTTP %i', async (status) => {
    get.mockRejectedValue(new HttpError(status, 'refused'))
    const wrapper = await mountPanel()
    expect(wrapper.html()).not.toContain('removal-proposals')
    expect(wrapper.find('[data-testid="load-error"]').exists()).toBe(false)
    expect(get).toHaveBeenCalledTimes(1)
  })

  it('shows an error alert, not an empty panel, when the status call fails with a server error', async () => {
    get.mockRejectedValueOnce(new HttpError(500, 'boom'))
    const wrapper = await mountPanel()
    const alert = wrapper.find('[data-testid="load-error"]')
    expect(alert.exists()).toBe(true)
    expect(alert.text()).toContain(en.llc.approvals.stuckCleanup.loadError)
    expect(wrapper.find('[data-testid="stuck-files"]').exists()).toBe(false)
  })

  it('retries a failed load and shows the data once it succeeds', async () => {
    get.mockRejectedValueOnce(new HttpError(500, 'boom'))
    const wrapper = await mountPanel()
    await wrapper.find('[data-testid="load-error"] button').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="load-error"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="stuck-files"]').exists()).toBe(true)
  })
})

describe('StuckFileCleanupPanel approval versions (#23882)', () => {
  const ROW = { ...PROPOSALS[0], status: 'pending', content_version: 'v1' }
  const rows = (wrapper: Awaited<ReturnType<typeof mountPanel>>) => wrapper.find('[data-testid="removal-proposals"]')
  const approve = (wrapper: Awaited<ReturnType<typeof mountPanel>>) => rows(wrapper).findAll('li button').find((b) => b.text() === en.llc.approvals.removals.approve)!

  beforeEach(() => {
    get.mockImplementation((url: string) => Promise.resolve(url.includes('/approval-gates/pending') ? [ROW] : STATUS))
  })

  const openDetails = (wrapper: Awaited<ReturnType<typeof mountPanel>>) => wrapper.get('[data-testid="approval-details-toggle"]').trigger('click')

  it('approves only after the details were opened; reject never waits', async () => {
    const wrapper = await mountPanel()
    expect(rows(wrapper).find('pre').exists()).toBe(false)
    expect(approve(wrapper).attributes('disabled')).toBeDefined()
    const reject = rows(wrapper).findAll('li button').find((b) => b.text() === en.llc.approvals.removals.reject)!
    expect(reject.attributes('disabled')).toBeUndefined()
    await openDetails(wrapper)
    expect(rows(wrapper).get('pre').text()).toContain('destructive_action')
    expect(approve(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('sends the version of the proposal on screen', async () => {
    const wrapper = await mountPanel()
    await openDetails(wrapper)
    await approve(wrapper).trigger('click')
    expect(post).toHaveBeenCalledWith('/api/approval-gates/a1/approve', { content_version: 'v1' })
  })

  it('shows the changed proposal and waits to be told it was read', async () => {
    const current = { ...ROW, description: 'now another file', content_version: 'v2' }
    post.mockRejectedValueOnce(new HttpError(409, 'changed', { detail: { message: 'm', content_version: 'v2', approval: current } }))
    const wrapper = await mountPanel()
    await openDetails(wrapper)
    await approve(wrapper).trigger('click')
    await flushPromises()
    expect(rows(wrapper).text()).toContain('now another file')
    expect(rows(wrapper).find('pre').exists()).toBe(true)
    expect(wrapper.get('[data-testid="approval-changed-fields"]').text()).toContain('description')
    expect(rows(wrapper).text()).toContain(en.approvals.version.changed)
    expect(approve(wrapper).attributes('disabled')).toBeDefined()
    expect(post).toHaveBeenCalledTimes(1)
    await wrapper.get('[data-testid="approval-changed-read"]').trigger('click')
    await approve(wrapper).trigger('click')
    expect(post).toHaveBeenLastCalledWith('/api/approval-gates/a1/approve', { content_version: 'v2' })
  })

  it('asks for a page reload when the decision needed a version', async () => {
    post.mockRejectedValue(new HttpError(409, 'reload', { detail: { message: 'm' } }))
    const wrapper = await mountPanel()
    await openDetails(wrapper)
    await approve(wrapper).trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="approval-reload"]').text()).toContain(en.approvals.version.reload)
    expect(post).toHaveBeenCalledTimes(1)
  })
})

describe('StuckFileCleanupPanel on the shared approvals store (#20988)', () => {
  const proposal = { ...PROPOSALS[0], id: 'a9', title: 'Remove deleted conversation file: late.txt' }
  const serve = (rows: () => unknown[]) =>
    get.mockImplementation((url: string) => Promise.resolve(url.includes('/approval-gates/pending') ? rows() : STATUS))

  it('shows a proposal that arrives as a live approval_pending event, without a reload', async () => {
    let waiting: unknown[] = []
    serve(() => waiting)
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="removal-proposals"]').exists()).toBe(false)

    waiting = [proposal]
    live.handler!({ event_type: 'approval_pending' })
    await flushPromises()

    expect(wrapper.get('[data-testid="removal-proposals"]').text()).toContain('late.txt')
  })

  it('lists a removal proposal once beside the waiting-for-you list on the same store', async () => {
    serve(() => PROPOSALS)
    const page = mount({ components: { Panel, WaitingForYou }, template: '<div><WaitingForYou /><Panel /></div>' }, { global: { plugins: [i18n] } })
    await flushPromises()

    expect(page.text().split(PROPOSALS[0].title)).toHaveLength(2)
    expect(page.get('[data-testid="waiting-for-you"]').text()).toContain('Something else')
  })

  it('offers no decision while the status read has not shown the viewer to be an admin', async () => {
    await useApprovalGatesStore().start() // the nav badge has already read the list
    get.mockRejectedValue(new HttpError(500, 'boom'))
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="load-error"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="removal-proposals"]').exists()).toBe(false)
  })

  it('says so when the pending list cannot be read', async () => {
    get.mockImplementation((url: string) =>
      url.includes('/approval-gates/pending') ? Promise.reject(new HttpError(500, 'boom')) : Promise.resolve(STATUS))
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="load-error"]').exists()).toBe(true)
  })
})
