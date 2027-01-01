// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Accept on a research source card (#12419, #18745): the card is accepted only once the server says so,
 * a failure is shown and leaves it open, a duplicate and a part are told, one click sends one request,
 * and only an administrator is offered Accept.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import { HttpError, RequestTimeoutError } from '@autobot/ui'

const stubT = (key: string, _params?: object) => key

vi.mock('vue-i18n', () => ({ useI18n: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { get: vi.fn(), post: vi.fn() } }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }),
}))

import { useI18n } from 'vue-i18n'
import appConfig from '@/config/AppConfig.js'
import { useUserStore, type UserProfile } from '@/stores/useUserStore'
import ApiClient from '@/utils/ApiClient'
import KnowledgeResearchPanel from '../KnowledgeResearchPanel.vue'

const URL = 'https://example.com/article'
const isIngest = (path: unknown) => String(path).endsWith('/knowledge_base/url')

/** What the ingest route answers; every other call succeeds with nothing. */
function ingestAnswers(answer: () => Promise<unknown>) {
  vi.mocked(ApiClient.post).mockImplementation(((path: string) =>
    isIngest(path) ? answer() : Promise.resolve({})) as typeof ApiClient.post)
}

const posted = (match: (path: unknown) => boolean) => vi.mocked(ApiClient.post).mock.calls.filter(([path]) => match(path))
const feedback = () => posted((path) => String(path).endsWith('/rag-feedback'))

function signIn(role: UserProfile['role']) {
  const person: UserProfile = {
    id: 'alice',
    username: 'alice',
    displayName: 'Alice',
    role,
    preferences: { theme: 'auto', language: 'en', timezone: 'UTC' },
    createdAt: new Date('2026-01-01T00:00:00Z'),
  }
  useUserStore().login(person, { token: 't' })
}

async function panelWithASource(pinia: Pinia, title = 'Relay notes') {
  const wrapper = mount(KnowledgeResearchPanel, {
    global: { plugins: [pinia], mocks: { $t: stubT }, stubs: { InteractiveScreenshot: true } },
  })
  const vm = wrapper.vm as unknown as { _handleEvent: (event: Record<string, unknown>) => void }
  vm._handleEvent({ event: 'research:result_found', url: URL, title, snippet: 'A summary.' })
  await flushPromises()
  return wrapper
}

describe('KnowledgeResearchPanel — accepting a source (#18745)', () => {
  let pinia: Pinia

  beforeEach(() => {
    pinia = createPinia()
    setActivePinia(pinia)
    vi.clearAllMocks()
    vi.mocked(useI18n).mockReturnValue({ t: stubT } as unknown as ReturnType<typeof useI18n>)
    vi.mocked(ApiClient.get).mockResolvedValue({})
    signIn('admin')
  })

  it('waits for the server, then says accepted, having sent the address and title', async () => {
    let finish: (answer: unknown) => void = () => {}
    ingestAnswers(() => new Promise((resolve) => (finish = resolve)))
    const wrapper = await panelWithASource(pinia)

    await wrapper.find('[data-testid="accept"]').trigger('click')
    expect(wrapper.find('[data-testid="accept"]').text()).toContain('knowledge.research.accepting')
    expect(wrapper.find('[data-testid="accept"]').attributes('aria-busy')).toBe('true')
    expect(wrapper.find('[data-testid="accept"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="reject"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="decision"]').exists()).toBe(false)

    finish({ status: 'success' })
    await flushPromises()

    expect(wrapper.find('[data-testid="decision"]').text()).toBe('knowledge.research.accepted')
    expect(posted(isIngest)[0][1]).toMatchObject({ url: URL, title: 'Relay notes' })
    expect(posted(isIngest)[0][2]).toEqual({ timeout: appConfig.getTimeout('knowledge') })
    expect(feedback()).toHaveLength(1)
  })

  it.each([
    [new HttpError(400, 'Failed to fetch URL', { detail: 'Failed to fetch URL' }), 'knowledge.research.acceptFailed'],
    [new HttpError(403), 'knowledge.research.acceptForbidden'],
    [new HttpError(413, '', { detail_code: 'upload.too_large' }), 'knowledge.research.acceptTooLarge'],
    [new HttpError(415, '', { detail_code: 'upload.unsupported_type' }), 'knowledge.research.acceptUnsupported'],
    [new RequestTimeoutError(300000), 'knowledge.research.acceptUnconfirmed'],
    [new HttpError(502), 'knowledge.research.acceptUnconfirmed'],
    [new HttpError(504), 'knowledge.research.acceptUnconfirmed'],
    [new TypeError('Failed to fetch'), 'knowledge.research.acceptUnconfirmed'], // the connection dropped
  ])('keeps the card open and shows why when it fails: %s', async (failure, key) => {
    ingestAnswers(() => Promise.reject(failure))
    const wrapper = await panelWithASource(pinia)

    await wrapper.find('[data-testid="accept"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="accept-error"] .aui-alert__message').text()).toBe(key)
    expect(wrapper.find('[data-testid="decision"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="accept"]').attributes('disabled')).toBeUndefined()
    expect(feedback()).toHaveLength(0)
  })

  it('says a duplicate is already in the knowledge base', async () => {
    ingestAnswers(() => Promise.resolve({ status: 'duplicate' }))
    const wrapper = await panelWithASource(pinia)

    await wrapper.find('[data-testid="accept"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="decision"]').text()).toBe('knowledge.research.alreadyStored')
    expect(wrapper.find('[data-testid="accept-error"]').exists()).toBe(false)
  })

  it('keeps the card open and says how much is stored when only a part is', async () => {
    const t = vi.fn(stubT)
    vi.mocked(useI18n).mockReturnValue({ t } as unknown as ReturnType<typeof useI18n>)
    ingestAnswers(() => Promise.resolve({ status: 'partial', chunks_stored: 1, chunks_total: 3 }))
    const wrapper = await panelWithASource(pinia)

    await wrapper.find('[data-testid="accept"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="accept-error"] .aui-alert__message').text()).toBe(
      'knowledge.research.acceptPartial',
    )
    expect(t).toHaveBeenCalledWith('knowledge.research.acceptPartial', { stored: 1, total: 3 })
    expect(wrapper.find('[data-testid="decision"]').exists()).toBe(false)
    expect(feedback()).toHaveLength(0)
  })

  it('sends no title for a source that has none', async () => {
    ingestAnswers(() => Promise.resolve({ status: 'success' }))
    const wrapper = await panelWithASource(pinia, '')

    await wrapper.find('[data-testid="accept"]').trigger('click')
    await flushPromises()

    expect((posted(isIngest)[0][1] as { title?: string }).title).toBeUndefined()
  })

  it('offers Accept to administrators only', async () => {
    signIn('user')
    const wrapper = await panelWithASource(pinia)

    expect(wrapper.find('[data-testid="accept"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="reject"]').exists()).toBe(true)
  })

  it('sends one request however often Accept is clicked while it runs', async () => {
    ingestAnswers(() => new Promise(() => {}))
    const wrapper = await panelWithASource(pinia)

    await wrapper.find('[data-testid="accept"]').trigger('click')
    await wrapper.find('[data-testid="accept"]').trigger('click')
    await wrapper.find('[data-testid="reject"]').trigger('click')

    expect(posted(isIngest)).toHaveLength(1)
    expect(feedback()).toHaveLength(0)
  })
})
