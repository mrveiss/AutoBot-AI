// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #20234: a person can see, approve and reject a pending removal proposal, and reset a stuck file.
// #20988: the proposals come from the shared approvals store, which follows the live events.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { formatBytes, HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const post = vi.fn()
type Handler = (event: { event_type: string }) => void
const live = vi.hoisted(() => ({ handler: null as Handler | null }))

vi.mock('@/services/LiveEventService', () => ({
  default: {
    subscribe: (_channel: string, cb: Handler) => {
      live.handler = cb
      return () => {}
    },
    onResync: () => () => {},
  },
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

/** The proposal is still listed and neither button can be used, with the reason named to assistive technology. */
function expectBlocked(wrapper: Awaited<ReturnType<typeof mountPanel>>) {
  const buttons = wrapper.findAll('[data-testid="removal-proposals"] li button').slice(0, 2)
  expect(buttons).toHaveLength(2)
  for (const button of buttons) {
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.attributes('aria-describedby')).toBe('removal-blocked-reason')
  }
  expect(wrapper.get('#removal-blocked-reason').text()).toBe(en.approvals.inbox.blocked)
}

describe('StuckFileCleanupPanel (#20234)', () => {
  it('lists only destructive-action proposals and approves one through the existing route', async () => {
    const wrapper = await mountPanel()
    const rows = wrapper.findAll('[data-testid="removal-proposals"] li')
    expect(rows).toHaveLength(1)
    await wrapper.get('[data-testid="approval-details-toggle"]').trigger('click')
    await rows[0].findAll('button')[0].trigger('click')
    expect(post).toHaveBeenCalledWith('/api/approval-gates/a1/approve', {})
  })

  it('shows the comments of a proposal beside its details, before they are opened', async () => {
    const comments = [{ id: 'c1', approval_id: 'a1', author: 'system', author_type: 'system', body: 'What this plan deletes: rows' }]
    get.mockImplementation((url: string) =>
      Promise.resolve(url.includes('/approval-gates/pending') ? [{ ...PROPOSALS[0], comments }] : STATUS)
    )
    const wrapper = await mountPanel()
    expect(wrapper.get('[data-testid="approval-comments"]').text()).toBe('What this plan deletes: rows')
  })

  it('rejects through the existing route', async () => {
    const wrapper = await mountPanel()
    const buttons = wrapper.findAll('[data-testid="removal-proposals"] li button')
    await buttons.find((b) => b.text() === en.llc.approvals.removals.reject)!.trigger('click')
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

describe('StuckFileCleanupPanel deleted files on disk (#20487)', () => {
  const NOTHING_STUCK = { ...STATUS, stuck_cleanup_files: 0, stuck_cleanup_bytes: 0, stuck_cleanup: [] }
  const text = en.llc.approvals.deletedOnDisk
  const serve = (status: object) =>
    get.mockImplementation((url: string) => Promise.resolve(url.includes('/approval-gates/pending') ? [] : status))
  const summary = (wrapper: Awaited<ReturnType<typeof mountPanel>>) => wrapper.find('[data-testid="deleted-on-disk"]')

  it('says how many files and bytes are on disk, and that none is removed without approval', async () => {
    const wrapper = await mountPanel()
    expect(summary(wrapper).text()).toContain(`3 deleted files (${formatBytes(2048)}) are still on disk`)
    expect(summary(wrapper).text()).toContain(text.hint)
    expect(summary(wrapper).text()).toContain(text.stuckIncluded)
  })

  it('shows the files on disk when none is stuck', async () => {
    serve({ ...NOTHING_STUCK, pending_cleanup_files: 1 })
    const wrapper = await mountPanel()
    expect(summary(wrapper).text()).toContain(`1 deleted file (${formatBytes(2048)}) is still on disk`)
    expect(summary(wrapper).text()).not.toContain(text.stuckIncluded)
    expect(wrapper.find('[data-testid="stuck-files"]').exists()).toBe(false)
  })

  it('says that no deleted file is left on disk', async () => {
    serve({ ...NOTHING_STUCK, pending_cleanup_files: 0, pending_cleanup_bytes: 0 })
    const wrapper = await mountPanel()
    expect(summary(wrapper).text()).toBe(text.none)
  })

  it('drops the figures and says so when a later load fails', async () => {
    const wrapper = await mountPanel()
    expect(summary(wrapper).exists()).toBe(true)
    get.mockRejectedValue(new HttpError(500, 'boom'))
    await wrapper.find('[data-testid="stuck-files"] button').trigger('click')
    await flushPromises()
    expect(summary(wrapper).exists()).toBe(false)
    expect(wrapper.get('[data-testid="load-error"]').text()).toContain(en.llc.approvals.stuckCleanup.loadError)
  })
})

describe('StuckFileCleanupPanel removal proposals past one page (#20487)', () => {
  const OTHERS = Array.from({ length: 1000 }, (_, i) => ({ ...PROPOSALS[1], id: `o${i}` }))
  const serve = (page: (url: string) => object[]) =>
    get.mockImplementation((url: string) =>
      Promise.resolve(url.includes('/approval-gates/pending') ? page(url) : STATUS)
    )

  it('reads on until a short page and lists a proposal found there', async () => {
    serve((url) => (url.endsWith('offset=0') ? OTHERS : [PROPOSALS[0]]))
    const wrapper = await mountPanel()
    expect(get).toHaveBeenCalledWith('/api/approval-gates/pending?limit=1000&offset=1000')
    expect(wrapper.findAll('[data-testid="removal-proposals"] li')).toHaveLength(1)
    expect(wrapper.find('[data-testid="removals-truncated"]').exists()).toBe(false)
  })

  it('stops at the page bound and says that proposals may be missing', async () => {
    serve(() => OTHERS)
    const wrapper = await mountPanel()
    expect(get).toHaveBeenCalledTimes(6) // the status and five pages
    expect(wrapper.get('[data-testid="removals-truncated"]').text()).toContain('5000')
  })

  it('blocks the proposals and drops the stuck list when the reload after a decision fails', async () => {
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="approval-details-toggle"]').trigger('click')
    get.mockRejectedValue(new HttpError(500, 'boom'))
    await wrapper.findAll('[data-testid="removal-proposals"] li button')[0].trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/approval-gates/a1/approve', {})
    expectBlocked(wrapper)
    expect(wrapper.find('[data-testid="stuck-files"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="load-error"]').exists()).toBe(true)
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

  it('blocks the rows of an earlier read when a live re-read fails, until one succeeds', async () => {
    const wrapper = await mountPanel()
    expect(wrapper.find('[data-testid="removal-proposals"]').exists()).toBe(true)
    serve(() => {
      throw new HttpError(500, 'boom')
    })
    live.handler!({ event_type: 'approval_approved' })
    await flushPromises()
    expectBlocked(wrapper)
    expect(wrapper.find('[data-testid="load-error"]').exists()).toBe(false) // the waiting list says it

    serve(() => PROPOSALS)
    live.handler!({ event_type: 'approval_pending' })
    await flushPromises()
    expect(wrapper.find('#removal-blocked-reason').exists()).toBe(false)
    const buttons = wrapper.findAll('[data-testid="removal-proposals"] li button')
    const reject = buttons.find((b) => b.text() === en.llc.approvals.removals.reject)!
    expect(reject.attributes('disabled')).toBeUndefined()
  })

  it('offers nothing old while a retry of a failed status read is still out', async () => {
    const wrapper = await mountPanel()
    get.mockRejectedValue(new HttpError(500, 'boom'))
    await wrapper.find('[data-testid="stuck-files"] button').trigger('click')
    await flushPromises()
    get.mockReturnValue(new Promise(() => {}))
    await wrapper.find('[data-testid="load-error"] button').trigger('click')
    expectBlocked(wrapper)
  })

  it('says once that the pending list cannot be read, beside the waiting-for-you list', async () => {
    get.mockImplementation((url: string) =>
      url.includes('/approval-gates/pending') ? Promise.reject(new HttpError(500, 'boom')) : Promise.resolve(STATUS))
    const both = { components: { Panel, WaitingForYou }, template: '<div><WaitingForYou /><Panel /></div>' }
    const page = mount(both, { global: { plugins: [i18n] } })
    await flushPromises()
    expect(page.findAll('[role="alert"]')).toHaveLength(1)
    expect(page.get('[data-testid="waiting-load-error"]').text()).toContain(en.approvals.inbox.loadFailed)
  })
})

describe('StuckFileCleanupPanel says what approving does (#24661)', () => {
  const row = (id: string, context: Record<string, unknown>, removes_data: boolean | null = false) =>
    ({ ...PROPOSALS[0], id, title: id, status: 'pending', context, removes_data })
  const serveRows = (...list: unknown[]) =>
    get.mockImplementation((url: string) => Promise.resolve(url.includes('/approval-gates/pending') ? list : STATUS))
  const section = (wrapper: Awaited<ReturnType<typeof mountPanel>>) => wrapper.get('[data-testid="removal-proposals"]')
  const card = (wrapper: Awaited<ReturnType<typeof mountPanel>>, id: string) => wrapper.get(`#removal-card-${id}`)
  const approveIn = (wrapper: Awaited<ReturnType<typeof mountPanel>>, id: string) =>
    card(wrapper, id).findAll('button').find((b) => b.text() === en.llc.approvals.removals.approve)!

  it('heads requests that remove nothing neutrally and says of none that it removes', async () => {
    serveRows(
      row('realign', { action: 'slm_backend_internal_key_realign' }),
      row('copy', { action: 'transcriber_store_relocate' }),
      row('ack', { action: 'secret_duplicate_cleanup', survivor_id: null }),
      row('orphans', { kind: 'attachment_orphan_files' }),
      row('unknown', {}, null),
    )
    const wrapper = await mountPanel()
    expect(section(wrapper).text()).toContain(en.llc.approvals.removals.title.replace('{count}', '5'))
    expect(section(wrapper).text()).toContain(en.llc.approvals.removals.hint)
    expect(section(wrapper).text()).not.toContain('permanently removes')
    expect(wrapper.find('[data-testid="removal-permanent"]').exists()).toBe(false)
  })

  it('says on a request that removes something, and only there, that it removes permanently', async () => {
    serveRows(
      row('wipe', { action: 'kb_wipe' }, true),
      row('dupes', { action: 'secret_duplicate_cleanup', survivor_id: 's1' }, true),
      row('spaces', { kind: 'workspace_disposal' }, true),
      row('copy', { action: 'transcriber_store_relocate' }),
    )
    const wrapper = await mountPanel()
    for (const id of ['wipe', 'dupes', 'spaces']) {
      expect(card(wrapper, id).get('[data-testid="removal-permanent"]').text()).toBe(en.llc.approvals.removals.permanent)
    }
    expect(card(wrapper, 'copy').find('[data-testid="removal-permanent"]').exists()).toBe(false)
  })

  it('says beside the grey Approve why it waits, and one click there opens the details', async () => {
    serveRows(row('copy', { action: 'transcriber_store_relocate' }))
    const wrapper = await mountPanel()
    const approve = approveIn(wrapper, 'copy')
    const reason = card(wrapper, 'copy').get('[data-testid="approval-open-first"]')
    expect(approve.attributes('disabled')).toBeDefined()
    expect(reason.text()).toBe(en.approvals.details.openToApprove)
    expect(approve.attributes('aria-describedby')).toBe(reason.attributes('id'))
    expect(approve.element.nextElementSibling).toBe(reason.element)
    await reason.trigger('click')
    expect(card(wrapper, 'copy').find('pre').exists()).toBe(true)
    expect(approveIn(wrapper, 'copy').attributes('disabled')).toBeUndefined()
    expect(approveIn(wrapper, 'copy').attributes('aria-describedby')).toBeUndefined()
    expect(wrapper.find('[data-testid="approval-open-first"]').exists()).toBe(false)
    expect(post).not.toHaveBeenCalled()
  })
})

describe('StuckFileCleanupPanel on a request that can no longer be carried out (#24664)', () => {
  const ROW = { ...PROPOSALS[0], status: 'pending', context: { action: 'transcriber_store_relocate' } }
  const notice = en.approvals.blocked.notice.replace('{reason}', en.approvals.blocked.reasons.no_old_store)
  const button = (wrapper: Awaited<ReturnType<typeof mountPanel>>, text: string) =>
    wrapper.findAll('#removal-card-a1 button').find((b) => b.text() === text)!
  const serve = (blocked_reason: string | null) =>
    get.mockImplementation((url: string) => {
      if (url.includes('/runnability')) return Promise.resolve({ blocked_reason })
      return Promise.resolve(url.includes('/approval-gates/pending') ? [ROW] : STATUS)
    })

  it('says so with the reason once its details are opened, keeps Approve off and lets Reject close it', async () => {
    serve('no_old_store')
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="approval-details-toggle"]').trigger('click')
    await flushPromises()
    expect(get).toHaveBeenCalledWith('/api/approval-gates/a1/runnability')
    const cannot = wrapper.get('[data-testid="approval-cannot-run"]')
    expect(cannot.text()).toContain(notice)
    const approve = button(wrapper, en.llc.approvals.removals.approve)
    expect(approve.attributes('disabled')).toBeDefined()
    expect(approve.attributes('aria-describedby')).toBe('removal-cannot-a1')
    await button(wrapper, en.llc.approvals.removals.reject).trigger('click')
    expect(post).toHaveBeenCalledWith('/api/approval-gates/a1/reject', {})
  })

  it('says so when the approval itself is refused for it', async () => {
    serve(null)
    post.mockRejectedValue(new HttpError(409, 'Conflict', { detail: { blocked_reason: 'no_old_store' } }))
    const wrapper = await mountPanel()
    await wrapper.get('[data-testid="approval-details-toggle"]').trigger('click')
    await flushPromises()
    await button(wrapper, en.llc.approvals.removals.approve).trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="approval-cannot-run"]').text()).toContain(notice)
    expect(button(wrapper, en.llc.approvals.removals.approve).attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="approval-reload"]').exists()).toBe(false)
  })
})
