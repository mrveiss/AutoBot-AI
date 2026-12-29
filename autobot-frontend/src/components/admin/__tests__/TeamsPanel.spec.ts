// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #22216: the teams tab lists the teams of one organization, makes one, and manages the members of the chosen one.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseSelectMenu, HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const { call, confirm, showToast } = vi.hoisted(() => ({ call: vi.fn(), confirm: vi.fn(), showToast: vi.fn() }))
vi.mock('@/composables/useToast', () => ({ useToast: () => ({ showToast }) }))
vi.mock('@/utils/ApiClient', () => ({ default: { call } }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: () => {}, info: () => {}, warn: () => {}, error: () => {} }),
}))

import TeamsPanel from '../TeamsPanel.vue'

const TEAMS = '/api/user-management/teams'
const MEMBERS = `${TEAMS}/{team_id}/members`
const MEMBER = `${MEMBERS}/{user_id}`
const PEOPLE = '/api/user-management/users/search'
const L = en.adminUsers.teams
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const inOrg = (org: string) => ({ headers: { 'X-Organization-Id': org } })
const team = (id: string, name: string) => ({
  id, name, org_id: 'o-1', description: null, settings: {}, is_default: false, member_count: 2, created_at: '', updated_at: '',
})
const member = (id: string, role: string) => ({
  user_id: id, username: id, email: `${id}@example.test`, display_name: null, role, joined_at: '2026-01-02T00:00:00Z',
})
let answers: Record<string, () => unknown>
let wrapper: VueWrapper

async function open() {
  wrapper = mount(TeamsPanel, { global: { plugins: [i18n], stubs: { teleport: true } }, attachTo: document.body })
  await flushPromises()
}
const press = async (name: string) => {
  const found = wrapper.findAll('button').find((b) => b.text() === name || b.attributes('aria-label') === name)
  if (!found) throw new Error(`no button: ${name}`)
  await found.trigger('click')
  await flushPromises()
}
const menu = (label: string) => {
  const found = wrapper.findAllComponents(BaseSelectMenu).find((c) => c.props('label') === label)
  if (!found) throw new Error(`no menu: ${label}`)
  return found
}
const pick = async (label: string, value: string) => {
  menu(label).vm.$emit('update:modelValue', value)
  await flushPromises()
}
const sent = (method: string, path: string) => call.mock.calls.filter(([m, p]) => m === method && p === path).map((c) => c[2])
const openTeam = async () => {
  await open()
  await press('Docs')
}

describe('TeamsPanel.vue', () => {
  beforeEach(() => {
    answers = {
      'get /api/user-management/organizations': () => ({ organizations: [{ id: 'o-1', name: 'Acme' }, { id: 'o-2', name: 'Other' }] }),
      [`get ${TEAMS}`]: () => ({ teams: [team('t-1', 'Docs'), team('t-2', 'Web')], total: 2, limit: 20, offset: 0 }),
      [`get ${MEMBERS}`]: () => [member('ada', 'owner'), member('bob', 'member')],
      [`get ${PEOPLE}`]: () => ({ users: [{ id: 'bob', name: 'Bob', type: 'user' }, { id: 'eve', name: 'Eve', type: 'user' }], available: true }),
    }
    call.mockImplementation(async (method: string, path: string) => answers[`${method} ${path}`]?.())
    confirm.mockResolvedValue(true)
  })
  afterEach(() => wrapper.unmount())

  it('lists the teams of the first organization, and of another one when it is chosen', async () => {
    await open()
    expect(sent('get', TEAMS)).toEqual([{ query: { limit: 20, offset: 0 }, ...inOrg('o-1') }])
    expect(wrapper.text()).toContain('Docs')
    await press('Docs')
    await pick(L.organization, 'o-2')
    expect(sent('get', TEAMS).at(-1)).toEqual({ query: { limit: 20, offset: 0 }, ...inOrg('o-2') })
    expect(wrapper.find('[data-testid="team-members"]').exists()).toBe(false) // it was a team of the other one
  })

  it('says so when there is no organization, and when they cannot be read', async () => {
    answers['get /api/user-management/organizations'] = () => ({ organizations: [] })
    await open()
    expect(wrapper.text()).toContain(L.noOrganizations)
    wrapper.unmount()
    answers['get /api/user-management/organizations'] = () => { throw new Error('down') }
    await open()
    expect(wrapper.get('[data-testid="team-organizations-failed"]').text()).toContain(L.organizationsFailed)
  })

  it('a list of teams that cannot be read is an error, not an empty list', async () => {
    answers[`get ${TEAMS}`] = () => { throw new Error('down') }
    await open()
    expect(wrapper.get('[data-testid="teams-failed"]').text()).toContain(L.loadFailed)
    expect(wrapper.text()).not.toContain(L.empty)
  })

  it('makes a team in the chosen organization', async () => {
    await open()
    await press(L.new)
    await wrapper.get('#team-form input[name="name"]').setValue(' Sales ')
    await wrapper.get('#team-form').trigger('submit')
    await flushPromises()
    expect(sent('post', TEAMS)).toEqual([{ body: { name: 'Sales', description: '', is_default: false }, ...inOrg('o-1') }])
    expect(sent('get', TEAMS)).toHaveLength(2)
    expect(wrapper.find('#team-form').exists()).toBe(false)
  })

  it('says that a team name is taken', async () => {
    answers[`post ${TEAMS}`] = () => { throw new HttpError(409, 'Conflict', { detail: 'Conflict' }) }
    await open()
    await press(L.new)
    await wrapper.get('#team-form input[name="name"]').setValue('Docs')
    await wrapper.get('#team-form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[data-testid="team-save-failed"]').text()).toContain(L.duplicate)
  })

  it('shows the members of the chosen team, and offers only people who are not in it', async () => {
    await openTeam()
    expect(sent('get', MEMBERS)).toEqual([{ path: { team_id: 't-1' }, ...inOrg('o-1') }])
    expect(wrapper.get('[data-testid="team-members"]').text()).toContain('ada@example.test')
    expect(menu(L.person).props('options')).toEqual([{ value: 'eve', label: 'Eve' }])
  })

  it('adds the chosen person with the chosen role, and reads members and teams again', async () => {
    await openTeam()
    await pick(L.person, 'eve')
    await pick(L.newRole, 'admin')
    await wrapper.get('[data-testid="team-member-add"]').trigger('submit')
    await flushPromises()
    expect(sent('post', MEMBER)).toEqual([{ path: { team_id: 't-1', user_id: 'eve' }, query: { role: 'admin' }, ...inOrg('o-1') }])
    expect(sent('get', MEMBERS)).toHaveLength(2)
    expect(sent('get', TEAMS)).toHaveLength(2) // the number of members in the list
  })

  it('announces what was done, and keeps it when the list of teams is read again', async () => {
    await openTeam()
    await pick(L.person, 'eve')
    await wrapper.get('[data-testid="team-member-add"]').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[data-testid="team-member-done"]').text()).toBe(L.added)
  })

  it('a person chosen for one team is not chosen for the next one', async () => {
    await openTeam()
    await pick(L.person, 'eve')
    await pick(L.newRole, 'owner')
    await press('Web')
    expect(menu(L.person).props('modelValue')).toBe('')
    expect(menu(L.newRole).props('modelValue')).toBe('member')
    await wrapper.get('[data-testid="team-member-add"]').trigger('submit')
    await flushPromises()
    expect(sent('post', MEMBER)).toEqual([])
  })

  it.each([[409, L.alreadyMember], [404, L.gone]])('says in words why adding was refused with %i', async (status, text) => {
    answers[`post ${MEMBER}`] = () => { throw new HttpError(status, 'Refused', { detail: 'Refused' }) }
    await openTeam()
    await pick(L.person, 'eve')
    await wrapper.get('[data-testid="team-member-add"]').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[data-testid="team-member-failed"]').text()).toContain(text)
  })

  it('names the team when a change failed after another team was opened', async () => {
    let refuse: (reason: Error) => void = () => {}
    answers[`patch ${MEMBER}`] = () => new Promise((_, reject) => { refuse = reject })
    await openTeam()
    await pick(L.roleOf.replace('{name}', 'bob'), 'admin')
    await press('Web')
    refuse(new HttpError(409, 'Conflict', { detail: 'Conflict' }))
    await flushPromises()
    expect(wrapper.get('[data-testid="team-member-failed"]').text()).toContain(`Docs: ${L.alreadyMember}`)
  })

  it('says it in a toast when a change failed after another organization was opened', async () => {
    let answer: (err: Error) => void = () => {}
    answers[`delete ${MEMBER}`] = () => new Promise((_, reject) => { answer = reject })
    await openTeam()
    await press(L.removeNamed.replace('{name}', 'bob'))
    await pick(L.organization, 'o-2')
    answer(new HttpError(404, 'Not Found', {}))
    await flushPromises()
    expect(showToast).toHaveBeenCalledWith(`Docs: ${L.gone}`, 'error')
  })

  it('the chosen team stays open when a refreshed list no longer shows it', async () => {
    await openTeam()
    answers[`get ${TEAMS}`] = () => ({ teams: [team('t-2', 'Web')], total: 1, limit: 20, offset: 0 })
    await press(en.common.refresh)
    expect(wrapper.get('[data-testid="team-members"]').text()).toContain('Docs')
  })

  it('changes a role', async () => {
    await openTeam()
    await pick(L.roleOf.replace('{name}', 'bob'), 'owner')
    expect(sent('patch', MEMBER)).toEqual([{ path: { team_id: 't-1', user_id: 'bob' }, body: { role: 'owner' }, ...inOrg('o-1') }])
  })

  it('removes a member after a confirmation, and nobody without one', async () => {
    const remove = L.removeNamed.replace('{name}', 'bob')
    confirm.mockResolvedValue(false)
    await openTeam()
    await press(remove)
    expect(sent('delete', MEMBER)).toEqual([])
    confirm.mockResolvedValue(true)
    await press(remove)
    expect(sent('delete', MEMBER)).toEqual([{ path: { team_id: 't-1', user_id: 'bob' }, ...inOrg('o-1') }])
  })

  it('does not offer to change or remove the only owner, and says why', async () => {
    await openTeam()
    expect(menu(L.roleOf.replace('{name}', 'ada')).props('disabled')).toBe(true)
    const remove = wrapper.findAll('button').find((b) => b.attributes('aria-label') === L.removeNamed.replace('{name}', 'ada'))
    expect(remove?.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain(L.oneOwner)
  })

  it('says why the server refused a change, and shows the stored role again', async () => {
    answers[`patch ${MEMBER}`] = () => { throw new HttpError(400, 'Bad Request', { detail: 'Invalid request' }) }
    await openTeam()
    await pick(L.roleOf.replace('{name}', 'bob'), 'owner')
    expect(wrapper.get('[data-testid="team-member-failed"]').text()).toContain(L.ownerNeeded)
    expect(menu(L.roleOf.replace('{name}', 'bob')).props('modelValue')).toBe('member')
  })

  it('a search for people that is not available is an error, not an empty result', async () => {
    answers[`get ${PEOPLE}`] = () => ({ users: [], available: false })
    await openTeam()
    expect(wrapper.text()).toContain(L.searchFailed)
    expect(wrapper.text()).not.toContain(L.nobodyFound)
  })

  it.each([[50, L.typeName], [49, L.nobodyFound]])(
    'with %i people found and all of them in the team, says %s',
    async (count, text) => {
      const ids = Array.from({ length: count }, (_, at) => `p-${at}`)
      answers[`get ${MEMBERS}`] = () => ids.map((id) => member(id, 'member'))
      answers[`get ${PEOPLE}`] = () => ({ users: ids.map((id) => ({ id, name: id, type: 'user' })), available: true })
      await openTeam()
      expect(menu(L.person).props('placeholder')).toBe(text)
    },
  )

  it('reads the members again on Refresh after reading them failed', async () => {
    answers[`get ${MEMBERS}`] = () => { throw new Error('down') }
    await openTeam()
    expect(wrapper.find('[data-testid="team-members-failed"]').exists()).toBe(true)
    answers[`get ${MEMBERS}`] = () => [member('ada', 'owner')]
    await press(en.common.refresh)
    expect(wrapper.find('[data-testid="team-members-failed"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="team-members"]').text()).toContain('ada@example.test')
  })

  it('the members of a team that was left do not replace those of the chosen one', async () => {
    let answerFirst: (value: unknown) => void = () => {}
    answers[`get ${MEMBERS}`] = () => new Promise((resolve) => { answerFirst = resolve })
    await openTeam()
    answers[`get ${MEMBERS}`] = () => [member('cat', 'owner')]
    await press('Web')
    answerFirst([member('ada', 'owner')])
    await flushPromises()
    const shown = wrapper.get('[data-testid="team-members"]').text()
    expect(shown).toContain('cat@example.test')
    expect(shown).not.toContain('ada@example.test')
  })
})
