// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Sharing a knowledge entry from its view (#18906): the two views that offer it, adding and removing
// people and teams, the text about who can read, and no button for a non-owner.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { HttpError } from '@autobot/ui'

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn(), call: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({
  ApiClient: class {
    get = api.get
    post = api.post
    put = api.put
    delete = api.delete
  },
  default: api,
}))
const user = vi.hoisted(() => ({ isAdmin: false }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => user }))

import KnowledgeShareAction from '../KnowledgeShareAction.vue'
import KnowledgeEntryDialog from '../KnowledgeEntryDialog.vue'
import KBSearchDocViewer from '../KBSearchDocViewer.vue'

const BASE = '/api/knowledge/collaboration/facts/f1'

function accessInfo(overrides: Record<string, unknown> = {}) {
  return {
    fact_id: 'f1',
    owner_id: 'u-owner',
    visibility: 'shared',
    group_ids: [],
    shared_with: ['u-ada'],
    can_edit: true,
    can_share: true,
    can_delete: true,
    has_access: true,
    ...overrides,
  }
}

const global = () => ({
  plugins: [createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })],
  stubs: { teleport: true },
})

async function mountAction() {
  const wrapper = mount(KnowledgeShareAction, { props: { factId: 'f1', factTitle: 'Runbook' }, global: global() })
  await flushPromises()
  return wrapper
}

function answerWith(users: Array<{ id: string; name: string }>): void {
  api.call.mockImplementation(async (_method: string, path: string) =>
    path.endsWith('my-teams') ? [{ id: 't-ops', name: 'Ops' }] : { available: true, users },
  )
}

async function openDialog() {
  const wrapper = await mountAction()
  await wrapper.get('[data-testid="share-entry"]').trigger('click')
  await flushPromises()
  return wrapper
}

describe('KnowledgeShareAction', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    user.isAdmin = false
    api.get.mockResolvedValue(accessInfo())
    api.post.mockResolvedValue({})
    api.delete.mockResolvedValue({})
    answerWith([{ id: 'u-ada', name: 'Ada' }, { id: 'u-bob', name: 'Bob' }])
  })

  it('is on the entry view', async () => {
    const entry = {
      id: 'f1', title: 'Runbook', content: 'c', source: 's', category: 'a', type: 'document' as const,
      tags: [], createdAt: new Date(), updatedAt: new Date(),
    }
    const wrapper = mount(KnowledgeEntryDialog, {
      props: { modelValue: true, mode: 'view', entry, categories: [], canSave: true },
      global: global(),
    })
    await flushPromises()

    expect(wrapper.find('[data-testid="share-entry"]').exists()).toBe(true)
  })

  it('is on the search result view, which every signed-in user can open', async () => {
    const result = { document: { id: 'f1', title: 'Runbook' }, score: 1, highlights: [] }
    const wrapper = mount(KBSearchDocViewer, {
      props: { result: result as never, content: 'c', query: 'q', loading: false },
      global: global(),
    })
    await flushPromises()

    expect(wrapper.find('[data-testid="share-entry"]').exists()).toBe(true)
  })

  it('shows nothing for an id with no stored fact', async () => {
    api.get.mockRejectedValue(new HttpError(404))
    const wrapper = await mountAction()

    expect(wrapper.text()).toBe('')
  })

  it('adds one of the own teams and lists it', async () => {
    const wrapper = await openDialog()
    api.get.mockResolvedValue(accessInfo({ shared_with: [], group_ids: ['t-ops'] }))
    await wrapper.get('[data-testid="share-add-team"]').trigger('click')
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith(`${BASE}/share`, { group_ids: ['t-ops'] })
    expect(wrapper.get('[data-testid="share-remove"]').attributes('aria-label')).toBe('Remove access for Ops')
  })

  it('removes a team, naming it on the button', async () => {
    api.get.mockResolvedValue(accessInfo({ visibility: 'group', shared_with: [], group_ids: ['t-ops'] }))
    const wrapper = await openDialog()
    const remove = wrapper.get('[data-testid="share-remove"]')
    expect(remove.attributes('aria-label')).toBe('Remove access for Ops')

    await remove.trigger('click')
    await flushPromises()

    expect(api.delete).toHaveBeenCalledWith(`${BASE}/share/t-ops?entity_type=group`)
  })

  it.each([
    ['organization', en.knowledge.share.organisationReads],
    ['public', en.knowledge.share.everyoneReads],
    ['system', en.knowledge.share.everyoneReads],
    ['private', en.knowledge.share.noAccess],
    ['shared', en.knowledge.share.noAccess],
    ['group', en.knowledge.share.noAccess],
  ])('says who reads a %s entry without shares', async (visibility, text) => {
    api.get.mockResolvedValue(accessInfo({ visibility, shared_with: [] }))
    const wrapper = await openDialog()

    expect(wrapper.get('[data-testid="share-audience"]').text()).toBe(text)
  })

  it.each(['general', 'autobot'])('says every signed-in user reads a private entry of level %s', async (level) => {
    api.get.mockResolvedValue(accessInfo({ visibility: 'private', shared_with: [], access_level: level }))
    const wrapper = await openDialog()

    expect(wrapper.get('[data-testid="share-audience"]').text()).toBe(en.knowledge.share.everyoneReads)
  })

  it.each([
    ['private', []],
    ['group', ['Ops']],
  ])('lists only the names a %s entry puts in force, and offers the others', async (visibility, listed) => {
    api.get.mockResolvedValue(accessInfo({ visibility, shared_with: ['u-ada'], group_ids: ['t-ops'] }))
    const wrapper = await openDialog()
    await wrapper.get('input').setValue('ad')
    await flushPromises()

    const labels = wrapper.findAll('[data-testid="share-remove"]').map((button) => button.attributes('aria-label'))
    expect(labels).toEqual(listed.map((name) => `Remove access for ${name}`))
    expect(wrapper.findAll('[data-testid="share-add"]').map((button) => button.text())).toContain('Ada')
    expect(wrapper.find('[data-testid="share-add-team"]').exists()).toBe(listed.length === 0)
  })

  it.each([
    { visibility: 'organization' },
    { visibility: 'public' },
    { visibility: 'system' },
    { visibility: 'private', access_level: 'general' },
    { visibility: 'shared', access_level: 'general' },
    { visibility: 'session' },
  ])('offers nothing where a name would change nothing: %o', async (state) => {
    api.get.mockResolvedValue(accessInfo({ ...state, group_ids: ['t-ops'] }))
    const wrapper = await openDialog()

    expect(wrapper.find('input').exists()).toBe(false)
    expect(wrapper.find('[data-testid="share-add-team"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="share-remove"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="share-audience"]').exists()).toBe(true)
  })

  it('says why a team was refused', async () => {
    api.post.mockRejectedValue(new HttpError(404, 'Team not found', { detail: 'Team not found' }))
    const wrapper = await openDialog()

    await wrapper.get('[data-testid="share-add-team"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(en.knowledge.share.teamNotFound)
  })

  it('says when the search has more matches than it shows', async () => {
    answerWith(Array.from({ length: 50 }, (_, index) => ({ id: `u-${index}`, name: `User ${index}` })))
    const wrapper = await openDialog()
    await wrapper.get('input').setValue('us')
    await flushPromises()

    expect(wrapper.get('[role="status"]').text()).toContain('Only the first 50 matches are shown')
  })

  it('says there are no results when every match already has access', async () => {
    answerWith([{ id: 'u-ada', name: 'Ada' }])
    const wrapper = await openDialog()
    await wrapper.get('input').setValue('ad')
    await flushPromises()

    expect(wrapper.get('[role="status"]').text()).toBe(en.knowledge.share.noResults)
  })

  it('tells a caller without an organisation why nobody can be searched', async () => {
    api.call.mockRejectedValue(new HttpError(400))
    const wrapper = await openDialog()

    expect(wrapper.text()).toContain(en.knowledge.share.noOrganisation)
  })

  it('shares the entry with a user found by search', async () => {
    const wrapper = await openDialog()
    await wrapper.get('input').setValue('bo')
    await flushPromises()

    const add = wrapper.findAll('[data-testid="share-add"]')
    expect(add.map((button) => button.text())).toEqual(['Bob'])
    await add[0].trigger('click')
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith(`${BASE}/share`, { user_ids: ['u-bob'] })
  })

  it('shows the current share by name and removes it', async () => {
    const wrapper = await openDialog()
    expect(wrapper.text()).toContain('Ada')

    api.get.mockResolvedValue(accessInfo({ shared_with: [], visibility: 'private' }))
    await wrapper.get('[data-testid="share-remove"]').trigger('click')
    await flushPromises()

    expect(api.delete).toHaveBeenCalledWith(`${BASE}/share/u-ada?entity_type=user`)
    expect(wrapper.text()).toContain(en.knowledge.share.noAccess)
  })

  it.each([
    [403, en.knowledge.share.notAllowed],
    [404, en.knowledge.share.entryNotFound],
    [409, en.knowledge.share.busy],
    [503, en.knowledge.share.unavailable],
    [500, en.knowledge.collaboration.errors.unshare],
  ])('says in its own words why a change was refused with %i', async (status, text) => {
    api.delete.mockRejectedValue(new HttpError(status, 'server words', { detail: 'server words' }))
    const wrapper = await openDialog()

    await wrapper.get('[data-testid="share-remove"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(text)
    expect(wrapper.text()).not.toContain('server words')
  })

  it('reads the list again after a refusal, since the change may be saved', async () => {
    api.delete.mockRejectedValue(new HttpError(500))
    const wrapper = await openDialog()
    api.get.mockResolvedValue(accessInfo({ shared_with: [], visibility: 'private' }))

    await wrapper.get('[data-testid="share-remove"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="share-remove"]').exists()).toBe(false)
    expect(wrapper.text()).toContain(en.knowledge.collaboration.errors.unshare)
  })

  it('shows no list when the access cannot be read again after a change', async () => {
    const wrapper = await openDialog()
    api.get.mockRejectedValue(new Error('Unavailable'))
    await wrapper.get('[data-testid="share-remove"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain(en.knowledge.collaboration.errors.accessInfo)
    expect(wrapper.find('[data-testid="share-remove"]').exists()).toBe(false)
  })

  it('does not show the search service message, which is not translated', async () => {
    api.call.mockResolvedValue({ available: false, users: [], message: 'server words' })
    const wrapper = await openDialog()
    await wrapper.get('input').setValue('ad')
    await flushPromises()

    expect(wrapper.text()).toContain(en.knowledge.share.searchUnavailable)
    expect(wrapper.text()).not.toContain('server words')
  })

  it('offers nothing to a reader who is neither owner nor administrator', async () => {
    api.get.mockResolvedValue(accessInfo({ can_share: false }))
    const wrapper = await mountAction()

    expect(api.get).toHaveBeenCalledWith(`${BASE}/access`)
    expect(wrapper.find('[data-testid="share-entry"]').exists()).toBe(false)
  })

  it('offers sharing to an administrator who is not the owner', async () => {
    user.isAdmin = true
    api.get.mockResolvedValue(accessInfo({ can_share: false }))
    const wrapper = await mountAction()

    expect(wrapper.find('[data-testid="share-entry"]').exists()).toBe(true)
  })
})
