// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #12695: a board can be renamed, and a sprint board can be made, from the boards page.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises, DOMWrapper, type VueWrapper } from '@vue/test-utils'
import userEvent from '@testing-library/user-event'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const { get, post, put, push } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), push: vi.fn() }))

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { companyId: 'coA' } }),
  useRouter: () => ({ push }),
}))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post, put }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import BoardsView from '../BoardsView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const text = en.llc.boards
const board = (id: string, type: 'kanban' | 'sprint', name: string) => ({
  id, company_id: 'coA', project_id: 'p1', sprint_id: type === 'sprint' ? 's1' : null, type, name, created_at: '', updated_at: '',
})

let wrapper: VueWrapper
let replies: Record<string, () => Promise<unknown>>

/** The dialogs are drawn at the end of the page, outside the view. */
const page = () => new DOMWrapper(document.body)
const byId = (id: string) => page().find(`[data-testid="${id}"]`)

async function show(): Promise<void> {
  wrapper = mount(BoardsView, {
    attachTo: document.body,
    global: { plugins: [i18n], stubs: { RouterLink: { props: ['to'], template: '<a :data-to="JSON.stringify(to)"><slot /></a>' } } },
  })
  await flushPromises()
}

async function openRename(): Promise<void> {
  const user = userEvent.setup()
  await user.click(wrapper.find('[data-testid="board-actions"]').element)
  await flushPromises()
  const item = page().findAll('[role="menuitem"]').find((i) => i.text() === text.rename)
  await user.click(item!.element)
  await flushPromises()
}

const cancelButton = () => page().findAll('button').find((b) => b.text() === en.common.cancel)
/** Every way out but the answer: Escape on the dialog, and its close button. */
async function expectLocked(): Promise<void> {
  expect(cancelButton()?.attributes('disabled')).toBeDefined()
  expect(page().find(`[aria-label="${en.ui.modal.closeDialog}"]`).exists()).toBe(false)
  await page().get('[role="dialog"]').trigger('keydown', { key: 'Escape' })
  expect(page().find('[role="dialog"]').exists()).toBe(true)
}
const nameField = () => byId('board-name').find('input')

beforeEach(() => {
  for (const mock of [get, post, put, push]) mock.mockReset()
  replies = {
    '/api/llc/boards': () => Promise.resolve([board('b1', 'kanban', 'Launch'), board('b2', 'sprint', 'Sprint 14')]),
    '/api/llc/companies/coA/projects': () => Promise.resolve([{ id: 'p1', name: 'Fleet' }, { id: 'p2', name: 'Voice' }]),
    '/api/llc/projects/p1/sprints': () => Promise.resolve([
      { id: 's1', name: 'Sprint 14', status: 'active' },
      { id: 's0', name: 'Sprint 13', status: 'closed' },
    ]),
    '/api/llc/projects/p2/sprints': () => Promise.resolve([{ id: 's9', name: 'Voice 1', status: 'planning' }]),
  }
  get.mockImplementation((url: string) => replies[url]())
})
afterEach(() => wrapper.unmount())

describe('BoardsView tiles', () => {
  it('counts the boards and links each to the page of its own type', async () => {
    await show()
    expect(wrapper.text()).toContain('2 boards')
    const targets = wrapper.findAll('[data-testid="board-link"]').map((a) => JSON.parse(a.attributes('data-to') ?? '{}'))
    expect(targets.map((to) => [to.name, to.params.boardId])).toEqual([['llc-kanban-board', 'b1'], ['llc-sprint-board', 'b2']])
  })

  it('says one board, not one boards', async () => {
    replies['/api/llc/boards'] = () => Promise.resolve([board('b1', 'kanban', 'Launch')])
    await show()
    expect(wrapper.text()).toContain('1 board ·')
  })

  it('names the board in the label of its menu', async () => {
    await show()
    const labels = wrapper.findAll('[data-testid="board-actions"]').map((b) => b.attributes('aria-label'))
    expect(labels).toEqual(['More actions for Launch', 'More actions for Sprint 14'])
  })
})

describe('renaming a board', () => {
  it('saves the trimmed name and shows it without a reload', async () => {
    put.mockResolvedValue({ ...board('b1', 'kanban', 'Release') })
    await show()
    await openRename()
    await nameField().setValue('  Release ')
    await byId('board-rename-save').trigger('click')
    await flushPromises()

    expect(put).toHaveBeenCalledWith('/api/llc/boards/b1', { name: 'Release' })
    expect(wrapper.text()).toContain('Release')
    expect(wrapper.text()).not.toContain('Launch')
    expect(wrapper.text()).toContain('Sprint 14')
    expect(byId('board-name').exists()).toBe(false)
  })

  it('cannot be closed while the name is being saved', async () => {
    let answer!: (saved: unknown) => void
    put.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    await show()
    await openRename()
    await nameField().setValue('Release')
    await byId('board-rename-save').trigger('click')
    await expectLocked()
    answer(board('b1', 'kanban', 'Release'))
    await flushPromises()
    expect(byId('board-name').exists()).toBe(false)
    expect(wrapper.text()).toContain('Release')
  })

  it('cannot save an empty or an unchanged name', async () => {
    await show()
    await openRename()
    expect(byId('board-rename-save').attributes('disabled')).toBeDefined()
    await nameField().setValue('   ')
    expect(byId('board-rename-save').attributes('disabled')).toBeDefined()
    await nameField().setValue('Release')
    expect(byId('board-rename-save').attributes('disabled')).toBeUndefined()
  })

  it('gives focus back to the menu button when the dialog is cancelled', async () => {
    await show()
    await openRename()
    // Let the closing menu hand focus back first: what is checked is the dialog's own hand-back.
    await new Promise((resolve) => setTimeout(resolve, 10))
    ;(nameField().element as HTMLInputElement).focus()
    await cancelButton()!.trigger('click')
    await flushPromises()
    expect(byId('board-name').exists()).toBe(false)
    expect(document.activeElement).toBe(wrapper.find('[data-testid="board-actions"]').element)
  })

  it('keeps the dialog and the typed name when the server refuses', async () => {
    put.mockRejectedValue(new Error('refused'))
    await show()
    await openRename()
    await nameField().setValue('Release')
    await byId('board-rename-save').trigger('click')
    await flushPromises()

    expect(byId('board-rename-failed').text()).toContain('refused')
    expect((nameField().element as HTMLInputElement).value).toBe('Release')
    expect(wrapper.text()).toContain('Launch')
  })
})

describe('making a sprint board', () => {
  async function openSprint(): Promise<void> {
    await show()
    await byId('new-sprint-board').trigger('click')
    await flushPromises()
  }
  const sprintNames = () => byId('board-sprint').findAll('option').slice(1).map((o) => o.text())

  it('asks for a project, then offers its sprints that are not over, and opens the new board', async () => {
    post.mockResolvedValue(board('b9', 'sprint', 'Sprint 14'))
    await openSprint()
    expect(byId('board-sprint').exists()).toBe(false)
    await byId('board-project').setValue('p1')
    await flushPromises()
    expect(sprintNames()).toEqual(['Sprint 14'])
    expect(byId('board-create').attributes('disabled')).toBeDefined()

    await byId('board-sprint').setValue('s1')
    await byId('board-create').trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/llc/boards/sprint', { company_id: 'coA', sprint_id: 's1', name: 'Sprint 14 · Fleet' })
    expect(push).toHaveBeenCalledWith({ name: 'llc-sprint-board', params: { companyId: 'coA', boardId: 'b9' } })
  })

  it('keeps the sprints of the project chosen last when an older reply arrives late', async () => {
    let answerFirst!: (sprints: unknown) => void
    replies['/api/llc/projects/p1/sprints'] = () => new Promise((resolve) => { answerFirst = resolve })
    await openSprint()
    await byId('board-project').setValue('p1')
    await byId('board-project').setValue('p2')
    await flushPromises()
    answerFirst([{ id: 's1', name: 'Sprint 14', status: 'active' }])
    await flushPromises()
    expect(sprintNames()).toEqual(['Voice 1'])
  })

  it('says a failed sprint list failed, not that there are none, and loads it again', async () => {
    const answer = replies['/api/llc/projects/p1/sprints']
    replies['/api/llc/projects/p1/sprints'] = () => Promise.reject(new Error('503'))
    await openSprint()
    await byId('board-project').setValue('p1')
    await flushPromises()
    expect(byId('board-list-failed').text()).toContain(text.sprintsFailed)
    expect(page().text()).not.toContain(text.noSprints)

    replies['/api/llc/projects/p1/sprints'] = answer
    await byId('board-list-failed').find('button').trigger('click')
    await flushPromises()
    expect(byId('board-list-failed').exists()).toBe(false)
    expect(sprintNames()).toEqual(['Sprint 14'])
  })

  it('cannot be closed while the board is being made, so the answer is not lost', async () => {
    let answer!: (made: unknown) => void
    post.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    await openSprint()
    await byId('board-project').setValue('p1')
    await flushPromises()
    await byId('board-sprint').setValue('s1')
    await byId('board-create').trigger('click')
    await expectLocked()
    answer(board('b9', 'sprint', 'Sprint 14 · Fleet'))
    await flushPromises()
    expect(push).toHaveBeenCalledOnce()
  })

  it('shows a refused create in the dialog and opens nothing, until another choice is made', async () => {
    post.mockRejectedValue(new Error('refused'))
    await openSprint()
    await byId('board-project').setValue('p1')
    await flushPromises()
    await byId('board-sprint').setValue('s1')
    await byId('board-create').trigger('click')
    await flushPromises()
    expect(byId('board-create-failed').text()).toContain('refused')
    expect(push).not.toHaveBeenCalled()
    await byId('board-project').setValue('p2')
    await flushPromises()
    expect(byId('board-create-failed').exists()).toBe(false)
  })
})

describe('making a Kanban board', () => {
  it('names the board after its project', async () => {
    post.mockResolvedValue(board('b8', 'kanban', 'Voice Kanban'))
    await show()
    await wrapper.findAll('button').find((b) => b.text() === text.newKanban)!.trigger('click')
    await flushPromises()
    await byId('board-project').setValue('p2')
    await byId('board-create').trigger('click')
    await flushPromises()
    expect(post).toHaveBeenCalledWith('/api/llc/boards/kanban', { company_id: 'coA', project_id: 'p2', name: 'Voice Kanban' })
    expect(push).toHaveBeenCalledWith({ name: 'llc-kanban-board', params: { companyId: 'coA', boardId: 'b8' } })
  })
})
