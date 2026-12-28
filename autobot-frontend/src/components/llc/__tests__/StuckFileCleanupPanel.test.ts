// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #20234: a person can see, approve and reject a pending removal proposal, and reset a stuck file.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const post = vi.fn()

const subscribe = vi.fn()

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post }) }))
vi.mock('@/services/LiveEventService', () => ({ default: { subscribe: (...args: unknown[]) => subscribe(...args) } }))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import Panel from '../StuckFileCleanupPanel.vue'
import { useApprovalGatesStore } from '@/stores/useApprovalGatesStore'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const STATUS = {
  pending_cleanup_files: 3,
  pending_cleanup_bytes: 2048,
  stuck_cleanup_files: 1,
  stuck_cleanup_bytes: 5,
  stuck_cleanup: [{ file_id: 'f1', file_size: 5, failed_attempts: 3, last_reason: 'outside' }],
}
const PROPOSALS = [
  { id: 'a1', title: 'Remove deleted conversation file: a.txt', description: 'd', approval_type: 'destructive_action' },
  { id: 'a2', title: 'Something else', description: 'd', approval_type: 'tool_use' },
]

const PENDING = '/api/approval-gates/pending'
const STATUS_ROUTE = '/api/conversation-files/cleanup/status'
const asked = (route: string) => get.mock.calls.filter(([url]) => url === route).length

/** The status route refuses or fails with *error*; the list of proposals is answered. */
function statusFails(error: HttpError) {
  get.mockImplementation((url: string) => (url === PENDING ? Promise.resolve(PROPOSALS) : Promise.reject(error)))
}

/** As in the app: the navigation has started the store before any page is opened. */
async function mountPanel() {
  setActivePinia(createPinia())
  await useApprovalGatesStore().start()
  const wrapper = mount(Panel, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

function answers(proposals: unknown[]) {
  get.mockImplementation((url: string) => Promise.resolve(url === PENDING ? proposals : STATUS))
}

beforeEach(() => {
  get.mockReset()
  post.mockReset()
  post.mockResolvedValue({})
  subscribe.mockReset()
  subscribe.mockReturnValue(() => undefined)
  answers(PROPOSALS)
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

  it.each([
    [3, '3 deleted files'],
    [1, '1 deleted file '],
  ])('says how many deleted files still take up space, and how much (#20487): %i', async (files, words) => {
    get.mockImplementation((url: string) =>
      Promise.resolve(url === PENDING ? [] : { ...STATUS, pending_cleanup_files: files }))
    const text = (await mountPanel()).get('[data-testid="cleanup-waiting"]').text()
    expect(text).toContain(words)
    expect(text).toContain('2 KB')
  })

  it('says nothing about waiting files when there are none', async () => {
    get.mockImplementation((url: string) =>
      Promise.resolve(url === PENDING ? [] : { ...STATUS, pending_cleanup_files: 0, pending_cleanup_bytes: 0 }))
    expect((await mountPanel()).find('[data-testid="cleanup-waiting"]').exists()).toBe(false)
  })

  it('shows a proposal that arrives as a live event, without a reload (#20988)', async () => {
    answers([])
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="removal-proposals"]').exists()).toBe(false)
    answers(PROPOSALS)
    const [channel, onEvent] = subscribe.mock.calls[0]
    expect(channel).toBe('global')
    onEvent({ event_type: 'approval_pending' })
    await flushPromises()
    expect(wrapper.get('[data-testid="removal-proposals"]').text()).toContain('a.txt')
  })

  it('reads the proposals once more on a visit: a lost event would hide one', async () => {
    await mountPanel()
    expect(asked(PENDING)).toBe(2)
    expect(asked(STATUS_ROUTE)).toBe(1)
  })

  it('counts again when a proposal was decided elsewhere (#20487)', async () => {
    const wrapper = await mountPanel()
    get.mockImplementation((url: string) =>
      Promise.resolve(url === PENDING ? [] : { ...STATUS, pending_cleanup_files: 2 }))
    subscribe.mock.calls[0][1]({ event_type: 'approval_approved' })
    await flushPromises()
    expect(wrapper.find('[data-testid="removal-proposals"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="cleanup-waiting"]').text()).toContain('2 deleted files')
  })

  it('offers a Retry when the proposals could not be read, and reads them again', async () => {
    get.mockImplementation((url: string) => (url === PENDING ? Promise.reject(new HttpError(500, 'boom')) : Promise.resolve(STATUS)))
    const wrapper = await mountPanel()
    answers(PROPOSALS)
    await wrapper.get('[data-testid="load-error"] button').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="load-error"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="removal-proposals"]').exists()).toBe(true)
  })

  it.each([401, 403])('hides the panel, the proposals too, on HTTP %i', async (status) => {
    statusFails(new HttpError(status, 'refused'))
    const wrapper = await mountPanel()
    expect(wrapper.html()).not.toContain('removal-proposals')
    expect(wrapper.find('[data-testid="load-error"]').exists()).toBe(false)
  })

  it('shows an error alert, not an empty panel, when the status call fails with a server error', async () => {
    statusFails(new HttpError(500, 'boom'))
    const wrapper = await mountPanel()
    const alert = wrapper.find('[data-testid="load-error"]')
    expect(alert.exists()).toBe(true)
    expect(alert.text()).toContain(en.llc.approvals.stuckCleanup.loadError)
    expect(wrapper.find('[data-testid="stuck-files"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="removal-proposals"]').exists()).toBe(false)
  })

  it('retries a failed load and shows the data once it succeeds', async () => {
    statusFails(new HttpError(500, 'boom'))
    const wrapper = await mountPanel()
    answers(PROPOSALS)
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
    answers([ROW])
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
