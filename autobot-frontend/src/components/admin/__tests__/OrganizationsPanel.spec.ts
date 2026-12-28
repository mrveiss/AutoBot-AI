// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #22216: the organizations tab reads, makes, changes and turns off organizations through their routes.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BasePagination, HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const { call, confirm } = vi.hoisted(() => ({ call: vi.fn(), confirm: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { call } }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: () => {}, info: () => {}, warn: () => {}, error: () => {} }),
}))

import OrganizationsPanel from '../OrganizationsPanel.vue'

const ROOT = '/api/user-management/organizations'
const ONE = `${ROOT}/{org_id}`
const L = en.adminUsers.organizations
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const ACME = {
  id: 'o-1', name: 'Acme', slug: 'acme', description: 'Tools', settings: {}, max_users: -1, is_active: true,
  created_at: '2026-01-02T00:00:00Z', updated_at: '2026-01-02T00:00:00Z',
}
const OFF = { ...ACME, id: 'o-2', name: 'Old', slug: 'old', max_users: 5, is_active: false }
let answers: Record<string, () => unknown>
let wrapper: VueWrapper

async function open() {
  wrapper = mount(OrganizationsPanel, { global: { plugins: [i18n], stubs: { teleport: true } }, attachTo: document.body })
  await flushPromises()
}
const button = (name: string) => {
  const found = wrapper.findAll('button').find((b) => b.text() === name || b.attributes('aria-label') === name)
  if (!found) throw new Error(`no button: ${name}`)
  return found
}
const press = async (name: string) => {
  await button(name).trigger('click')
  await flushPromises()
}
const named = (text: string, name = 'Acme') => text.replace('{name}', name)
/** The requests with this method, without the reads of the list. */
const sent = (method: string) => call.mock.calls.filter(([m, path]) => m === method && !(m === 'get' && path === ROOT))
const reads = () => call.mock.calls.filter(([m, path]) => m === 'get' && path === ROOT)
const submit = async () => {
  await wrapper.get('#organization-form').trigger('submit')
  await flushPromises()
}

describe('OrganizationsPanel.vue', () => {
  beforeEach(() => {
    answers = {
      [`get ${ROOT}`]: () => ({ organizations: [ACME, OFF], total: 2, limit: 20, offset: 0 }),
      [`get ${ONE}`]: () => ACME,
      [`get ${ONE}/stats`]: () => ({ users: { current: 7, max: 'unlimited', can_add: true }, teams: { current: 3 } }),
    }
    call.mockImplementation(async (method: string, path: string) => answers[`${method} ${path}`]?.())
    confirm.mockResolvedValue(true)
  })
  afterEach(() => wrapper.unmount())

  it('lists the organizations with their limit and state', async () => {
    await open()
    expect(reads()[0]?.[2]).toEqual({ query: { limit: 20, offset: 0, include_inactive: false } })
    for (const text of ['Acme', 'acme', L.noLimit, 'Old', '5', en.adminUsers.statusInactive]) expect(wrapper.text()).toContain(text)
  })

  it('asks for the inactive ones too when that is ticked', async () => {
    await open()
    await wrapper.get('input[name="include-inactive"]').setValue(true)
    await flushPromises()
    expect(reads().at(-1)?.[2]).toEqual({ query: { limit: 20, offset: 0, include_inactive: true } })
  })

  it('a list that cannot be read is an error, not an empty list', async () => {
    answers[`get ${ROOT}`] = () => { throw new Error('down') }
    await open()
    expect(wrapper.get('[data-testid="organizations-failed"]').text()).toContain(L.loadFailed)
    expect(wrapper.text()).not.toContain(L.empty)
  })

  it('shows how much an organization is used when its row is opened', async () => {
    await open()
    expect(sent('get')).toEqual([])
    await press(named(L.showUse))
    expect(sent('get')).toEqual([['get', `${ONE}/stats`, { path: { org_id: 'o-1' } }]])
    const use = wrapper.get('[data-testid="organization-use"]').text()
    for (const text of ['7', '3', en.common.yes]) expect(use).toContain(text)
  })

  it('makes an organization; an empty short name and limit are left to the server', async () => {
    await open()
    await press(L.new)
    await wrapper.get('input[name="name"]').setValue(' New one ')
    await submit()
    expect(sent('post')).toEqual([
      ['post', ROOT, { body: { name: 'New one', description: '', max_users: -1, slug: null } }],
    ])
    expect(reads()).toHaveLength(2)
    expect(wrapper.find('#organization-form').exists()).toBe(false)
  })

  it('changes what the server has now, not what the list showed', async () => {
    answers[`get ${ONE}`] = () => ({ ...ACME, name: 'Acme Ltd', max_users: 9 })
    await open()
    await press(named(L.editNamed))
    expect(wrapper.get<HTMLInputElement>('input[name="name"]').element.value).toBe('Acme Ltd')
    expect(wrapper.find('input[name="slug"]').exists()).toBe(false)
    await wrapper.get('input[name="max-users"]').setValue('12')
    await submit()
    expect(sent('patch')).toEqual([
      ['patch', ONE, { path: { org_id: 'o-1' }, body: { name: 'Acme Ltd', description: 'Tools', max_users: 12 } }],
    ])
  })

  it('does not save a limit that is not a whole number of 1 or more', async () => {
    await open()
    await press(named(L.editNamed))
    await wrapper.get('input[name="max-users"]').setValue('0')
    expect(wrapper.text()).toContain(L.maxUsersInvalid)
    await submit()
    expect(sent('patch')).toEqual([])
  })

  it('says that a name is taken, and keeps the form', async () => {
    answers[`post ${ROOT}`] = () => { throw new HttpError(409, 'Conflict', { detail: 'Conflict' }) }
    await open()
    await press(L.new)
    await wrapper.get('input[name="name"]').setValue('Acme')
    await submit()
    expect(wrapper.get('[data-testid="organization-save-failed"]').text()).toContain(L.duplicate)
    expect(wrapper.get<HTMLInputElement>('input[name="name"]').element.value).toBe('Acme')
  })

  it('turns an organization off after a confirmation; one that is off already has no button for it', async () => {
    await open()
    expect(wrapper.findAll('button').some((b) => b.attributes('aria-label') === named(L.deactivateNamed, 'Old'))).toBe(false)
    await press(named(L.deactivateNamed))
    expect(confirm).toHaveBeenCalledWith({ title: L.deactivateTitle, message: named(L.deactivateConfirm) })
    expect(sent('post')).toEqual([['post', `${ONE}/deactivate`, { path: { org_id: 'o-1' } }]])
    expect(reads()).toHaveLength(2)
  })

  it('sends nothing when the confirmation is declined', async () => {
    confirm.mockResolvedValue(false)
    await open()
    await press(named(L.deactivateNamed))
    expect(sent('post')).toEqual([])
  })

  it('shows a failure and reads the list again, because the change may have been stored', async () => {
    answers[`post ${ONE}/deactivate`] = () => { throw new Error('') }
    await open()
    await press(named(L.deactivateNamed))
    const shown = wrapper.get('[data-testid="organization-failed"]').text()
    expect(shown).toContain(named(L.deactivateFailed))
    expect(shown).not.toContain(en.common.retry)
    expect(reads()).toHaveLength(2)
  })

  it('offers to repeat the request when the sign-ins could not be ended, though the organization is off by then', async () => {
    answers[`post ${ONE}/deactivate`] = () => { throw new HttpError(503, 'Service Unavailable', { detail: 'Repeat the request' }) }
    await open()
    answers[`get ${ROOT}`] = () => ({ organizations: [OFF], total: 1, limit: 20, offset: 0 })
    await press(named(L.deactivateNamed))
    expect(wrapper.get('[data-testid="organization-failed"]').text()).toContain('Repeat the request')

    answers[`post ${ONE}/deactivate`] = () => undefined
    await press(en.common.retry)
    expect(sent('post')).toHaveLength(2)
    expect(sent('post')[1]).toEqual(['post', `${ONE}/deactivate`, { path: { org_id: 'o-1' } }])
    expect(wrapper.find('[data-testid="organization-failed"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="organization-done"]').text()).toBe(named(L.deactivated))
  })

  it('still offers to repeat it after another organization was turned off', async () => {
    const other = { ...ACME, id: 'o-3', name: 'Other' }
    answers[`get ${ROOT}`] = () => ({ organizations: [ACME, other], total: 2, limit: 20, offset: 0 })
    answers[`post ${ONE}/deactivate`] = () => { throw new HttpError(503, 'Service Unavailable', { detail: 'Repeat the request' }) }
    await open()
    await press(named(L.deactivateNamed))

    answers[`post ${ONE}/deactivate`] = () => undefined
    await press(named(L.deactivateNamed, 'Other'))
    expect(wrapper.get('[data-testid="organization-done"]').text()).toBe(named(L.deactivated, 'Other'))
    await press(en.common.retry)
    expect(sent('post').at(-1)).toEqual(['post', `${ONE}/deactivate`, { path: { org_id: 'o-1' } }])
    expect(wrapper.find('[data-testid="organization-failed"]').exists()).toBe(false)
  })

  it('goes to the last page that is left when the only row of a page is gone', async () => {
    answers[`get ${ROOT}`] = () => ({ organizations: [ACME], total: 21, limit: 20, offset: 0 })
    await open()
    wrapper.getComponent(BasePagination).vm.$emit('update:page', 2)
    await flushPromises()
    answers[`get ${ROOT}`] = () => ({ organizations: [ACME], total: 20, limit: 20, offset: 0 })
    await press(named(L.deactivateNamed))
    expect(reads().at(-1)?.[2]).toEqual({ query: { limit: 20, offset: 0, include_inactive: false } })
    expect(wrapper.get('tbody').text()).toContain('Acme')
  })

  it('reads the figures of the open row again with the list', async () => {
    await open()
    await press(named(L.showUse))
    answers[`get ${ONE}/stats`] = () => ({ users: { current: 8, max: 'unlimited', can_add: true }, teams: { current: 3 } })
    await press(en.common.refresh)
    expect(wrapper.get('[data-testid="organization-use"]').text()).toContain('8')
  })
})
