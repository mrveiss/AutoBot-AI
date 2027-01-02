// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #22216, #24103, #24094: the organizations tab reads, makes, changes, turns off and on, and deletes organizations through their routes.

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { defineComponent, h } from 'vue'
import { BasePagination, HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const { call, confirm } = vi.hoisted(() => ({ call: vi.fn(), confirm: vi.fn() }))
vi.mock('@/utils/ApiClient', () => ({ default: { call } }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: () => {}, info: () => {}, warn: () => {}, error: () => {} }),
}))

import OrganizationsPanel from '../OrganizationsPanel.vue'
import { useOrganizationChanges } from '@/composables/useOrganizationsAdmin'

/** As the view does it: it holds the changes, and the panel is there only while its tab is shown. */
const Host = defineComponent({
  props: { shown: { type: Boolean, default: true } },
  setup(props) {
    const changes = useOrganizationChanges()
    return () => (props.shown ? h(OrganizationsPanel, { changes }) : h('p'))
  },
})

const ROOT = '/api/user-management/organizations'
const ONE = `${ROOT}/{org_id}`
const L = en.adminUsers.organizations
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en' })
beforeAll(() => i18n.global.setLocaleMessage('en', en as never))
const ACME = {
  id: 'o-1', name: 'Acme', slug: 'acme', description: 'Tools', settings: {}, max_users: -1, is_active: true,
  created_at: '2026-01-02T00:00:00Z', updated_at: '2026-01-02T00:00:00Z',
}
const OFF = { ...ACME, id: 'o-2', name: 'Old', slug: 'old', max_users: 5, is_active: false }
let answers: Record<string, () => unknown>
let wrapper: VueWrapper

async function open() {
  wrapper = mount(Host, { global: { plugins: [i18n], stubs: { teleport: true } }, attachTo: document.body })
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
    expect(sent('get')).toContainEqual(['get', ONE, { path: { org_id: 'o-1' } }])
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

  it('offers to activate only one that is off, asks first, and shows the list as it is after it', async () => {
    await open()
    expect(wrapper.findAll('button').some((b) => b.attributes('aria-label') === named(L.activateNamed))).toBe(false)
    answers[`get ${ROOT}`] = () => ({ organizations: [ACME, { ...OFF, is_active: true }], total: 2, limit: 20, offset: 0 })
    await press(named(L.activateNamed, 'Old'))
    expect(confirm).toHaveBeenCalledWith({ title: L.activateTitle, message: named(L.activateConfirm, 'Old') })
    expect(sent('post')).toEqual([['post', `${ONE}/activate`, { path: { org_id: 'o-2' } }]])
    expect(wrapper.get('[data-testid="organization-done"]').text()).toBe(named(L.activated, 'Old'))
    expect(wrapper.get('tbody').text()).not.toContain(en.adminUsers.statusInactive)
    expect(button(named(L.deactivateNamed, 'Old')).exists()).toBe(true)
  })

  it('activates nothing when the confirmation is declined', async () => {
    confirm.mockResolvedValue(false)
    await open()
    await press(named(L.activateNamed, 'Old'))
    expect(sent('post')).toEqual([])
  })

  it('repeats the activation, not another change, when it was not finished', async () => {
    answers[`post ${ONE}/activate`] = () => { throw new HttpError(503, 'Service Unavailable', { detail: 'Repeat the request' }) }
    await open()
    await press(named(L.activateNamed, 'Old'))

    answers[`post ${ONE}/activate`] = () => undefined
    await press(en.common.retry)
    expect(sent('post').map(([, path]) => path)).toEqual([`${ONE}/activate`, `${ONE}/activate`])
    expect(wrapper.find('[data-testid="organization-unfinished"]').exists()).toBe(false)
  })

  it('says before deactivating that it can be activated again, and that sign-ins stay ended', async () => {
    await open()
    await press(named(L.deactivateNamed))
    const message = confirm.mock.calls.at(-1)?.[0].message as string
    expect(message).toContain('You can activate it again on this page when inactive organizations are shown.')
    expect(message).toContain('The sign-ins that are ended now stay ended.')
  })

  it('sends nothing when the confirmation is declined', async () => {
    confirm.mockResolvedValue(false)
    await open()
    await press(named(L.deactivateNamed))
    expect(sent('post')).toEqual([])
  })

  it('does not know what became of a request that failed without an answer, and reads the list again', async () => {
    answers[`post ${ONE}/deactivate`] = () => { throw new Error('') }
    await open()
    await press(named(L.deactivateNamed))
    expect(wrapper.get('[data-testid="organization-unfinished"]').text()).toContain(named(L.deactivateUnknown))
    expect(wrapper.find('[data-testid="organization-failed"]').exists()).toBe(false)
    expect(reads()).toHaveLength(2)
  })

  it('offers to repeat the request when the sign-ins could not be ended, though the organization is off by then', async () => {
    answers[`post ${ONE}/deactivate`] = () => { throw new HttpError(503, 'Service Unavailable', { detail: 'Repeat the request' }) }
    await open()
    answers[`get ${ROOT}`] = () => ({ organizations: [OFF], total: 1, limit: 20, offset: 0 })
    await press(named(L.deactivateNamed))
    expect(wrapper.get('[data-testid="organization-unfinished"]').text()).toContain('Repeat the request')

    answers[`post ${ONE}/deactivate`] = () => undefined
    await press(en.common.retry)
    expect(sent('post')).toHaveLength(2)
    expect(sent('post')[1]).toEqual(['post', `${ONE}/deactivate`, { path: { org_id: 'o-1' } }])
    expect(wrapper.find('[data-testid="organization-unfinished"]').exists()).toBe(false)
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
    expect(wrapper.find('[data-testid="organization-unfinished"]').exists()).toBe(false)
  })

  it('deletes an organization after a confirmation that says what goes, also one that is off', async () => {
    await open()
    expect(button(named(L.deleteNamed, 'Old')).exists()).toBe(true)
    answers[`get ${ROOT}`] = () => ({ organizations: [OFF], total: 1, limit: 20, offset: 0 })
    await press(named(L.deleteNamed))
    expect(confirm).toHaveBeenCalledWith({ title: L.deleteTitle, message: named(L.deleteConfirm) })
    // Exactly the path: no query, so never `hard_delete`.
    expect(sent('delete')).toEqual([['delete', ONE, { path: { org_id: 'o-1' } }]])
    expect(wrapper.get('[data-testid="organization-done"]').text()).toBe(named(L.deleted))
    expect(reads()).toHaveLength(2)
  })

  it('deletes nothing when the confirmation is declined', async () => {
    confirm.mockResolvedValue(false)
    await open()
    await press(named(L.deleteNamed))
    expect(sent('delete')).toEqual([])
    expect(reads()).toHaveLength(1)
  })

  it('shows why the server refuses a deletion, and offers no repeat', async () => {
    const detail = 'This organization still has child companies. Move or delete them first.'
    answers[`delete ${ONE}`] = () => { throw new HttpError(409, 'Conflict', { detail }) }
    await open()
    await press(named(L.deleteNamed))
    expect(wrapper.get('[data-testid="organization-failed"]').text()).toContain(detail)
    expect(wrapper.find('[data-testid="organization-unfinished"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="organization-done"]').text()).toBe('')
    expect(wrapper.get('tbody').text()).toContain('Acme')
  })

  it('repeats the deletion, not a deactivation, when the sign-ins could not be ended', async () => {
    answers[`delete ${ONE}`] = () => { throw new HttpError(503, 'Service Unavailable', { detail: 'Repeat the request' }) }
    await open()
    answers[`get ${ROOT}`] = () => ({ organizations: [OFF], total: 1, limit: 20, offset: 0 })
    await press(named(L.deleteNamed))

    answers[`delete ${ONE}`] = () => undefined
    await press(en.common.retry)
    expect(sent('delete')).toHaveLength(2)
    expect(sent('post')).toEqual([])
    expect(wrapper.find('[data-testid="organization-unfinished"]').exists()).toBe(false)
  })

  it('keeps the repeat of a deactivation when deleting the same organization is refused', async () => {
    answers[`post ${ONE}/deactivate`] = () => { throw new HttpError(503, 'Service Unavailable', { detail: 'Repeat the request' }) }
    answers[`delete ${ONE}`] = () => { throw new HttpError(409, 'Conflict', { detail: 'Refused' }) }
    await open()
    await press(named(L.deactivateNamed))
    await press(named(L.deleteNamed))
    expect(wrapper.get('[data-testid="organization-failed"]').text()).toContain('Refused')
    await press(en.common.retry)
    expect(sent('post')).toHaveLength(2)
  })

  const refuse = (status: number, detail: string) => () => {
    throw new HttpError(status, detail, { detail })
  }
  const offers = () => wrapper.findAll('[data-testid="organization-unfinished"]')
  const retry = async (offer = 0) => {
    await offers()[offer].get('button').trigger('click')
    await flushPromises()
  }

  it('keeps the offer until the change succeeds, not only until it is tried again', async () => {
    answers[`post ${ONE}/deactivate`] = refuse(503, 'Repeat the request')
    await open()
    await press(named(L.deactivateNamed))

    for (const status of [500, 408, 429]) {
      answers[`post ${ONE}/deactivate`] = refuse(status, 'Not now')
      await retry()
      expect(offers()).toHaveLength(1)
      // The offer keeps what the server said; this repeat ended without saying anything about it.
      expect(wrapper.get('[data-testid="organization-failed"]').text()).toContain(named(L.deactivateUnknown))
      expect(offers()[0].text()).toContain('Repeat the request')
    }
    answers[`post ${ONE}/deactivate`] = () => { throw new Error('offline') }
    await retry()
    expect(offers()).toHaveLength(1)

    answers[`post ${ONE}/deactivate`] = () => undefined
    await retry()
    expect(offers()).toHaveLength(0)
  })

  it.each([
    ['a 503 with the same reason', refuse(503, 'Repeat the request'), refuse(503, 'Repeat the request')],
    ['no answer, twice', () => { throw new Error('') }, () => { throw new Error('') }],
  ])('does not say the same sentence twice after %s', async (_, first, second) => {
    answers[`delete ${ONE}`] = first
    await open()
    await press(named(L.deleteNamed))
    answers[`delete ${ONE}`] = second
    await retry()
    expect(offers()).toHaveLength(1)
    expect(wrapper.find('[data-testid="organization-failed"]').exists()).toBe(false)
  })

  it('ends the offer when the server refuses the repeat for good', async () => {
    answers[`post ${ONE}/deactivate`] = refuse(503, 'Repeat the request')
    await open()
    await press(named(L.deactivateNamed))
    answers[`post ${ONE}/deactivate`] = refuse(404, 'No such organization')
    await retry()
    expect(offers()).toHaveLength(0)
    expect(wrapper.get('[data-testid="organization-failed"]').text()).toContain('No such organization')
  })

  it('offers to repeat it for each organization that is unfinished', async () => {
    const other = { ...ACME, id: 'o-3', name: 'Other' }
    answers[`get ${ROOT}`] = () => ({ organizations: [ACME, other], total: 2, limit: 20, offset: 0 })
    answers[`post ${ONE}/deactivate`] = refuse(503, 'Repeat the request')
    await open()
    await press(named(L.deactivateNamed))
    await press(named(L.deactivateNamed, 'Other'))
    expect(offers().map((offer) => offer.text())).toEqual([expect.stringContaining('Acme'), expect.stringContaining('Other')])

    answers[`post ${ONE}/deactivate`] = () => undefined
    await retry(0)
    expect(sent('post').at(-1)).toEqual(['post', `${ONE}/deactivate`, { path: { org_id: 'o-1' } }])
    expect(offers()).toHaveLength(1)
    expect(offers()[0].text()).toContain('Other')
  })

  it.each([
    ['a timeout', () => { throw new Error('Request timeout after 30000ms') }],
    ['a 502', refuse(502, 'Bad Gateway')],
    ['a 504', refuse(504, 'Gateway Timeout')],
    ['a 503 without a reason', () => { throw new HttpError(503, 'Service Unavailable') }],
  ])('offers the repeat after %s, without saying that anything was stored', async (_, fail) => {
    answers[`delete ${ONE}`] = fail
    await open()
    await press(named(L.deleteNamed))
    expect(offers()).toHaveLength(1)
    expect(offers()[0].text()).toContain(named(L.deleteUnknown))
  })

  it('asks again before it repeats, and sends nothing when that is declined', async () => {
    answers[`delete ${ONE}`] = refuse(503, 'Repeat the request')
    await open()
    await press(named(L.deleteNamed))
    confirm.mockResolvedValue(false)
    await retry()
    expect(confirm).toHaveBeenCalledTimes(2)
    expect(confirm).toHaveBeenLastCalledWith({ title: L.deleteTitle, message: named(L.deleteConfirm) })
    expect(sent('delete')).toHaveLength(1)
    expect(offers()).toHaveLength(1)
  })

  it('names the organization and the change of each offer', async () => {
    const other = { ...ACME, id: 'o-3', name: 'Other' }
    answers[`get ${ROOT}`] = () => ({ organizations: [ACME, other], total: 2, limit: 20, offset: 0 })
    answers[`delete ${ONE}`] = () => { throw new Error('') }
    answers[`post ${ONE}/deactivate`] = () => { throw new Error('') }
    await open()
    await press(named(L.deleteNamed))
    await press(named(L.deactivateNamed, 'Other'))
    expect(offers()[0].text()).toContain(named(L.deleteNamed))
    expect(offers()[1].text()).toContain(named(L.deactivateNamed, 'Other'))
    expect(offers().map((offer) => offer.get('button').attributes('aria-label'))).toEqual([
      L.retryNamed.replace('{action}', named(L.deleteNamed)),
      L.retryNamed.replace('{action}', named(L.deactivateNamed, 'Other')),
    ])
  })

  it('keeps an answer that arrives while another tab is shown', async () => {
    let answer: (err: Error) => void = () => {}
    answers[`post ${ONE}/deactivate`] = () => new Promise((_, reject) => { answer = reject })
    await open()
    await press(named(L.deactivateNamed))
    await wrapper.setProps({ shown: false })
    answer(new HttpError(503, 'Service Unavailable', { detail: 'Repeat the request' }))
    await flushPromises()

    await wrapper.setProps({ shown: true })
    await flushPromises()
    expect(offers()[0].text()).toContain('Repeat the request')
  })

  it('says what the user limit does', async () => {
    await open()
    await press(L.new)
    expect(wrapper.text()).toContain(
      'Leave it empty for no limit. Beyond the limit no more users can be added or activated; lowering it removes nobody.',
    )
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
