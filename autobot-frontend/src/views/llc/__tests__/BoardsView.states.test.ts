// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #12703: one create button, also when there are no boards. #12707: an empty list and a failed
// load each say so, and are not mistaken for each other.

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { companyId: 'coA' } }),
  useRouter: () => ({ push: vi.fn() }),
}))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post: vi.fn() }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import BoardsView from '../BoardsView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const BOARD = {
  id: 'b1', company_id: 'coA', project_id: 'p1', sprint_id: null, type: 'kanban', name: 'Launch', created_at: '', updated_at: '',
}

let wrapper: VueWrapper

async function show(boards: Promise<unknown>): Promise<void> {
  get.mockReturnValueOnce(boards)
  wrapper = mount(BoardsView, { attachTo: document.body, global: { plugins: [i18n], stubs: { RouterLink: { props: ['to'], template: '<a><slot /></a>' } } } })
  await flushPromises()
}

const createButtons = () => wrapper.findAll('button').filter((b) => b.text() === en.llc.boards.newKanban)
const has = (id: string) => wrapper.find(`[data-testid="${id}"]`).exists()

describe('BoardsView states', () => {
  // Every other read (the projects of the create dialog) answers empty.
  beforeEach(() => { get.mockReset().mockResolvedValue([]) })
  afterEach(() => wrapper.unmount())

  it('an empty list says so and offers one create button', async () => {
    await show(Promise.resolve([]))
    expect(wrapper.get('[data-testid="boards-empty"]').text()).toContain(en.llc.boards.empty)
    expect(createButtons()).toHaveLength(1)
    await createButtons()[0].trigger('click')
    expect(document.body.textContent).toContain(en.llc.boards.createTitle)
  })

  it('a list with boards shows them, with one create button and no empty state', async () => {
    await show(Promise.resolve([BOARD]))
    expect(wrapper.text()).toContain('Launch')
    expect(has('boards-empty')).toBe(false)
    expect(createButtons()).toHaveLength(1)
  })

  it('a failed load is not shown as an empty list, and Retry loads again', async () => {
    await show(Promise.reject(new Error('503')))
    expect(wrapper.get('[data-testid="boards-load-error"]').text()).toContain(en.llc.boards.loadFailed)
    expect(has('boards-empty')).toBe(false)
    get.mockResolvedValueOnce([BOARD])
    await wrapper.findAll('button').find((b) => b.text() === en.llc.board.retry)?.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Launch')
    expect(has('boards-load-error')).toBe(false)
  })
})
