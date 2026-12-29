// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #21383: the maintenance pages say a delete was sent for approval, not that it happened.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { HttpError } from '@autobot/ui'

const { mockCall, mockGet, mockPost } = vi.hoisted(() => ({
  mockCall: vi.fn(),
  mockGet: vi.fn(),
  mockPost: vi.fn(),
}))

vi.mock('@/utils/ApiClient', () => ({ default: { call: mockCall, get: mockGet, post: mockPost } }))
vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  BaseButton: { props: ['disabled'], template: '<button :disabled="disabled"><slot /></button>' },
  BaseAlert: { props: ['message'], template: '<div class="alert">{{ message }}<slot /></div>' },
}))
vi.mock('@/components/ui/Icon.vue', () => ({ default: { template: '<i />' } }))
vi.mock('@/components/ui/EmptyState.vue', () => ({ default: { props: ['message'], template: '<p>{{ message }}</p>' } }))
vi.mock('@/composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({ confirm: () => Promise.resolve(true) }),
}))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }),
}))
vi.mock('@/stores/useLlcCompanyStore', () => ({ useLlcCompanyStore: () => ({ selectedCompanyId: 'c1' }) }))

import CleanupStatistics from '../CleanupStatistics.vue'
import DeduplicationManager from '../DeduplicationManager.vue'
import SessionOrphanManager from '../SessionOrphanManager.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const RouterLink = { props: ['to'], template: '<a :data-to="to.name"><slot /></a>' }
const OPTIONS = { global: { plugins: [i18n], stubs: { RouterLink } } }
type Page = Pick<VueWrapper, 'find' | 'findAll'>

const PENDING = {
  status: 'pending_approval',
  approval_id: 'a-1',
  approval_status: 'pending',
  proposed_count: 3,
  remaining_count: null,
  differing_count: null,
}
const WAITING = { ...PENDING, differing_count: 2 }
const NOTHING = { status: 'success', proposed_count: 0, message: 'Nothing to remove' }

const button = (wrapper: Page, label: string) =>
  wrapper.findAll('button').find((candidate) => candidate.text().includes(label))!

async function click(wrapper: Page, label: string) {
  await button(wrapper, label).trigger('click')
  await flushPromises()
}

const notice = (wrapper: Page) => wrapper.find('[data-testid="maintenance-proposal"]')

beforeEach(() => {
  vi.clearAllMocks()
  vi.spyOn(window, 'confirm').mockReturnValue(true)
})

describe('SessionOrphanManager', () => {
  const SCAN = {
    status: 'success',
    total_facts_checked: 9,
    facts_with_session_tracking: 5,
    orphaned_count: 3,
    orphaned_sessions: 1,
    session_breakdown: { s1: 3 },
    orphaned_facts: [],
  }

  async function cleanUp(reply: unknown) {
    mockCall.mockImplementation((method: string) =>
      method === 'get' ? Promise.resolve(SCAN) : Promise.resolve(reply),
    )
    const wrapper = mount(SessionOrphanManager, OPTIONS)
    await click(wrapper, en.knowledge.sessionOrphan.scanNow)
    await click(wrapper, en.knowledge.sessionOrphan.cleanUp)
    return wrapper
  }

  it('reads the flat scan body and says the proposal waits for approval, with a link', async () => {
    const wrapper = await cleanUp({ ...PENDING, preserved_count: 1 })
    expect(mockCall).toHaveBeenCalledWith('delete', '/api/knowledge-maintenance/session-orphans', {
      query: { dry_run: false, preserve_important: true },
    })
    expect(notice(wrapper).text()).toContain('Sent for approval. Entries proposed: 3')
    expect(notice(wrapper).text()).toContain('Entries kept and left alone: 1')
    expect(notice(wrapper).find('a').attributes('data-to')).toBe('llc-approvals')
  })

  it('says when a proposal already waits', async () => {
    const wrapper = await cleanUp(WAITING)
    expect(notice(wrapper).text()).toContain('already waiting for approval')
    expect(notice(wrapper).text()).toContain('found now: 2')
  })

  it('says when the earlier proposal was sent back, without a link to a page that does not list it', async () => {
    const wrapper = await cleanUp({ ...WAITING, approval_status: 'revision_requested' })
    expect(notice(wrapper).text()).toContain('sent back for revision')
    expect(notice(wrapper).find('a').exists()).toBe(false)
  })

  it('says when there is nothing to remove', async () => {
    const wrapper = await cleanUp(NOTHING)
    expect(notice(wrapper).text()).toContain('Nothing to remove.')
    expect(notice(wrapper).find('a').exists()).toBe(false)
  })
})

describe('DeduplicationManager', () => {
  async function scan() {
    mockPost.mockResolvedValue({
      status: 'success',
      total_facts_scanned: 4,
      total_duplicates: 2,
      duplicate_groups_found: 1,
      differing_content_count: 5,
      duplicates: [],
    })
    mockGet.mockResolvedValue({
      status: 'success',
      total_facts_checked: 4,
      orphaned_count: 1,
      not_checked_count: 6,
      orphaned_facts: [],
    })
    const wrapper = mount(DeduplicationManager, OPTIONS)
    await click(wrapper, en.knowledge.deduplication.scanForIssues)
    return wrapper
  }

  it('shows the new counts in the preview', async () => {
    const wrapper = await scan()
    expect(wrapper.find('[data-testid="differing-content"]').text()).toContain('5')
    expect(wrapper.find('[data-testid="not-checked"]').text()).toContain('6')
  })

  it.each([
    [en.knowledge.deduplication.removeAllDuplicates, 'post', '/api/knowledge-maintenance/deduplicate'],
    [en.knowledge.deduplication.removeAllOrphans, 'delete', '/api/knowledge-maintenance/orphans'],
  ])('%s shows the proposal, not an error', async (label, method, path) => {
    mockCall.mockResolvedValue(PENDING)
    const wrapper = await scan()
    await click(wrapper, label)
    expect(mockCall).toHaveBeenCalledWith(method, path, { query: { dry_run: false } })
    expect(notice(wrapper).text()).toContain('Sent for approval. Entries proposed: 3')
    expect(wrapper.find('.error-state').exists()).toBe(false)
  })

  it.each([
    [new HttpError(403), en.knowledge.deduplication.errorRemoveOrphans],
    [HttpError.withDetail(403, 'Forbidden', 'Admin only'), 'Admin only'],
  ])('keeps an error an error, without the raw status', async (failure, shown) => {
    mockCall.mockRejectedValue(failure)
    const wrapper = await scan()
    await click(wrapper, en.knowledge.deduplication.removeAllOrphans)
    expect(wrapper.find('.error-state').text()).toBe(shown)
    expect(notice(wrapper).exists()).toBe(false)
  })
})

describe('CleanupStatistics', () => {
  const SCAN = {
    status: 'success',
    dry_run: true,
    issues_found: { empty_facts: 3, orphaned_tags: 0, malformed_metadata: 0 },
  }

  async function run(reply: unknown) {
    mockCall.mockResolvedValueOnce(SCAN).mockResolvedValueOnce(reply)
    const wrapper = mount(CleanupStatistics, OPTIONS)
    await click(wrapper, en.knowledge.cleanup.scanForIssues)
    await click(wrapper, en.knowledge.cleanup.runCleanup)
    return wrapper
  }

  it('says the clean-up was sent for approval and records that', async () => {
    const wrapper = await run({ ...SCAN, ...PENDING, dry_run: false })
    expect(notice(wrapper).text()).toContain('Sent for approval. Entries proposed: 3')
    expect(wrapper.emitted('cleanup-complete')?.[0]?.[0]).toMatchObject({
      details: expect.stringContaining('Sent for approval'),
    })
  })

  it('records nothing when a proposal already waits', async () => {
    const wrapper = await run({ ...SCAN, ...WAITING, dry_run: false })
    expect(notice(wrapper).text()).toContain('already waiting for approval')
    expect(wrapper.emitted('cleanup-complete')).toBeUndefined()
  })

  it('shows a failed scan as an error, not as a clean knowledge base', async () => {
    mockCall.mockResolvedValue({ status: 'error', message: 'Cleanup operation failed' })
    const wrapper = mount(CleanupStatistics, OPTIONS)
    await click(wrapper, en.knowledge.cleanup.scanForIssues)
    expect(wrapper.text()).toContain('Cleanup operation failed')
    expect(wrapper.text()).not.toContain(en.knowledge.cleanup.noIssuesFound)
  })
})
