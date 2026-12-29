// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #21909: company secrets on the Secrets page. They belong to the company in the address, not to the selected one, and
// the client adds the selected company by itself only on /llc pages: every call from here names its company.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent } from 'vue'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const { get, post, del, push, confirm, answerConfirm, store } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  del: vi.fn(),
  push: vi.fn(),
  confirm: vi.fn(),
  answerConfirm: vi.fn(),
  store: { companies: [] as { id: string; name: string }[], hasCompanies: true, fetchCompanies: vi.fn(), selectCompany: vi.fn() },
}))

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post, delete: del }) }))
vi.mock('@/stores/useLlcCompanyStore', () => ({ useLlcCompanyStore: () => store }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm, _resolve: answerConfirm }) }))
vi.mock('vue-router', async (importOriginal) => ({ ...(await importOriginal<typeof import('vue-router')>()), useRouter: () => ({ push }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import CompanySecrets from '../CompanySecrets.vue'
import LlcBreadcrumb from '../LlcBreadcrumb.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const modalStub = defineComponent({ props: { modelValue: Boolean }, template: '<div v-if="modelValue"><slot /></div>' })
const scope = { headers: { 'X-Organization-Id': 'c1' } }
const row = (name: string, revoked_at: string | null = null) => ({
  name,
  version: 2,
  created_by_agent_id: 'devops',
  created_at: '2026-10-02T14:20:00Z',
  updated_at: '2026-10-02T14:20:00Z',
  revoked_at,
})

async function mountSection(companyId = 'c1') {
  const wrapper = mount(CompanySecrets, {
    props: { companyId },
    global: { plugins: [i18n], stubs: { BaseModal: modalStub, LlcBreadcrumb: true } },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  store.companies = [{ id: 'c1', name: 'Alpha' }, { id: 'c2', name: 'Bravo' }]
  store.hasCompanies = true
  get.mockResolvedValue([row('GITHUB_TOKEN'), row('HF_TOKEN', '2026-10-03T00:00:00Z')])
  post.mockResolvedValue({})
  del.mockResolvedValue({})
  confirm.mockResolvedValue(true)
})

describe('CompanySecrets', () => {
  it('lists the names of the company it was opened for, with the counts and no value', async () => {
    const wrapper = await mountSection()
    expect(get).toHaveBeenCalledWith('/api/llc/secrets/c1', scope)
    expect(wrapper.text()).toContain('GITHUB_TOKEN')
    expect(wrapper.text()).toContain('1 active · 1 revoked')
    expect(wrapper.findAll('[data-testid="revoke-secret"]')).toHaveLength(1)
  })

  it('creates a secret for that company and reloads', async () => {
    const wrapper = await mountSection()
    await wrapper.find('[data-testid="new-secret"]').trigger('click')
    const [name, value] = wrapper.findAll('form input')
    await name.setValue(' NEW_KEY ')
    await value.setValue('v')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/llc/secrets/c1', { name: 'NEW_KEY', value: 'v' }, scope)
    expect(get).toHaveBeenCalledTimes(2)
    expect(wrapper.find('form').exists()).toBe(false)
  })

  it('does not replace a secret through the create form', async () => {
    const wrapper = await mountSection()
    await wrapper.find('[data-testid="new-secret"]').trigger('click')
    const [name, value] = wrapper.findAll('form input')
    await name.setValue('GITHUB_TOKEN ')
    await value.setValue('v')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(post).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="secret-save-failed"]').text()).toContain('A secret with this name exists')
  })

  it('offers no rotation while the same secret is being revoked', async () => {
    let finish!: (answer: unknown) => void
    del.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)))
    const wrapper = await mountSection()
    await wrapper.find('[data-testid="revoke-secret"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="rotate-secret"]').attributes('disabled')).toBeDefined()
    finish({})
    await flushPromises()
    expect(wrapper.find('[data-testid="rotate-secret"]').attributes('disabled')).toBeUndefined()
  })

  it('keeps the form and says why when the server refuses the save', async () => {
    post.mockRejectedValue(new HttpError(403, 'Forbidden', { detail: 'Company owner or admin required' }))
    const wrapper = await mountSection()
    await wrapper.find('[data-testid="rotate-secret"]').trigger('click')
    await wrapper.findAll('form input')[1].setValue('v')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('form').exists()).toBe(true)
    expect(wrapper.find('[data-testid="secret-save-failed"]').text()).toContain('Company owner or admin required')
  })

  it('revokes only after a confirmation, and names the company', async () => {
    const wrapper = await mountSection()
    confirm.mockResolvedValueOnce(false)
    await wrapper.find('[data-testid="revoke-secret"]').trigger('click')
    await flushPromises()
    expect(del).not.toHaveBeenCalled()
    await wrapper.find('[data-testid="revoke-secret"]').trigger('click')
    await flushPromises()
    expect(del).toHaveBeenCalledWith('/api/llc/secrets/c1/GITHUB_TOKEN', scope)
  })

  it('keeps the list on screen when a revoke fails', async () => {
    del.mockRejectedValue(new Error('down'))
    const wrapper = await mountSection()
    await wrapper.find('[data-testid="revoke-secret"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="company-secrets-action-failed"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('GITHUB_TOKEN')
  })

  it('opens another company through its link', async () => {
    const wrapper = await mountSection()
    await wrapper.find('[data-testid="company-select"]').setValue('c2')
    expect(push).toHaveBeenCalledWith({ path: '/secrets', query: { view: 'company', company: 'c2' } })
  })

  it('shows the refusal, and no empty list, for a company the person may not see', async () => {
    get.mockRejectedValue(new HttpError(403, 'Forbidden', { detail: 'Not a member of this company' }))
    const wrapper = await mountSection('c9')
    expect(wrapper.get('[data-testid="company-secrets-load-failed"]').text()).toContain('Not a member of this company')
    expect(wrapper.find('[data-testid="secrets-empty"]').exists()).toBe(false)
    expect(store.selectCompany).not.toHaveBeenCalled()
  })

  it('makes the company it opened the selected one', async () => {
    await mountSection()
    expect(store.selectCompany).toHaveBeenCalledExactlyOnceWith('c1')
  })

  it('asks for a company, and nothing of the server, when the address names none', async () => {
    const wrapper = await mountSection('')
    expect(wrapper.find('[data-testid="no-company"]').exists()).toBe(true)
    // The router refuses a link to the dashboard of no company.
    expect(wrapper.findComponent(LlcBreadcrumb).props('items')).toHaveLength(2)
    expect(wrapper.find('[data-testid="new-secret"]').exists()).toBe(false)
    expect(get).not.toHaveBeenCalled()
  })

  it('shows the newest list when an older read ends later', async () => {
    get.mockResolvedValueOnce([row('FIRST'), row('SECOND')])
    const wrapper = await mountSection()
    let finishOlder!: (rows: unknown) => void
    get.mockReturnValueOnce(new Promise((resolve) => (finishOlder = resolve))).mockResolvedValueOnce([row('NEWEST')])
    const [first, second] = wrapper.findAll('[data-testid="revoke-secret"]')
    await first.trigger('click')
    await flushPromises()
    await second.trigger('click')
    await flushPromises()
    finishOlder([row('OLDER')])
    await flushPromises()
    expect(wrapper.text()).toContain('NEWEST')
    expect(wrapper.text()).not.toContain('OLDER')
  })

  it('selects no company once it is left, not even when a revoke ends later', async () => {
    let answerRead!: (rows: unknown) => void
    get.mockReturnValueOnce(new Promise((resolve) => (answerRead = resolve)))
    const reading = await mountSection()
    reading.unmount()
    answerRead([row('LATE')])
    await flushPromises()
    expect(store.selectCompany).not.toHaveBeenCalled()

    const revoking = await mountSection()
    store.selectCompany.mockClear()
    get.mockClear()
    let answerRevoke!: (answer: unknown) => void
    del.mockReturnValueOnce(new Promise((resolve) => (answerRevoke = resolve)))
    await revoking.get('[data-testid="revoke-secret"]').trigger('click')
    await flushPromises()
    revoking.unmount()
    answerRevoke({})
    await flushPromises()
    expect(get).not.toHaveBeenCalled()
    expect(store.selectCompany).not.toHaveBeenCalled()
  })

  it('takes its question back when it is left before the answer', async () => {
    const wrapper = await mountSection()
    confirm.mockReturnValueOnce(new Promise(() => {}))
    await wrapper.get('[data-testid="revoke-secret"]').trigger('click')
    wrapper.unmount()
    expect(answerConfirm).toHaveBeenCalledExactlyOnceWith(false)
  })

  it('leaves the dialog of the app alone when it asked nothing', async () => {
    const wrapper = await mountSection()
    wrapper.unmount()
    expect(answerConfirm).not.toHaveBeenCalled()
  })

  it('offers a subsidiary the list does not hold by its id, and loads the list once', async () => {
    store.companies = []
    store.hasCompanies = false
    const wrapper = await mountSection()
    expect((wrapper.find('[data-testid="company-select"]').element as HTMLSelectElement).value).toBe('c1')
    expect(store.fetchCompanies).toHaveBeenCalledTimes(1)
  })
})
