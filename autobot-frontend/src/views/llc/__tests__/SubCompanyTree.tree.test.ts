// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #23405: the sub-company tree on the kit BaseTree.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const { get, push } = vi.hoisted(() => ({ get: vi.fn(), push: vi.fn() }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import SubCompanyTree from '../SubCompanyTree.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const node = (id: string, children: unknown[] = []) => ({ id, name: `Company ${id}`, llc_status: 'active', children })
const forest = node('a', [node('b', [node('c')])])
const serve = (url: string) => Promise.resolve(url === '/api/llc/companies/' ? [{ id: 'a' }] : forest)
const goesTo = (id: string) => ({ path: '/llc/dashboard', query: { company: id } })

let wrapper: VueWrapper
async function show(): Promise<void> {
  wrapper = mount(SubCompanyTree, { attachTo: document.body, global: { plugins: [i18n] } })
  await flushPromises()
}

const row = (key: string) => wrapper.find(`[data-tree-key="${key}"]`)

async function press(key: string, from: string): Promise<void> {
  ;(row(from).element as HTMLElement).focus()
  await row(from).trigger('keydown', { key })
  await flushPromises()
}

beforeEach(() => {
  get.mockImplementation(serve)
})

describe('SubCompanyTree', () => {
  it('is a named tree with the root open and deeper levels closed', async () => {
    await show()
    expect(wrapper.get('[role="tree"]').attributes('aria-label')).toBe(en.llc.companyTree.title)
    expect(row('a').attributes('aria-expanded')).toBe('true')
    expect(row('b').attributes('aria-expanded')).toBe('false')
    expect(row('c').exists()).toBe(false)
  })

  it.each(['paused', 'archived', 'onboarding'] as const)('says the status its dot shows in colour: %s', async (status) => {
    get.mockImplementation((url: string) =>
      Promise.resolve(url === '/api/llc/companies/' ? [{ id: 'a' }] : { ...node('a'), llc_status: status }),
    )
    await show()
    expect(row('a').get('[role="img"]').attributes('aria-label')).toBe(en.llcCompanyStatus[status])
  })

  it('goes to the company on a card click, not on a chevron click', async () => {
    await show()
    await wrapper.find('[data-tree-key="b"] > div .aui-tree__chevron').trigger('click')
    expect(row('c').exists()).toBe(true)
    expect(push).not.toHaveBeenCalled()
    await wrapper.find('[data-tree-key="c"] > div .font-semibold').trigger('click')
    expect(push).toHaveBeenCalledWith(goesTo('c'))
  })

  it('opens and goes to a company from the keyboard', async () => {
    await show()
    await press('ArrowRight', 'b')
    expect(row('c').exists()).toBe(true)
    await press('Enter', 'b')
    expect(push).toHaveBeenCalledWith(goesTo('b'))
  })

  it('says it is loading, then that there are no companies', async () => {
    get.mockReturnValue(new Promise(() => {}))
    await show()
    expect(wrapper.text()).toContain(en.llc.companyTree.loading)
    wrapper.unmount()
    get.mockResolvedValue([])
    await show()
    expect(wrapper.text()).toContain(en.llc.companyTree.empty)
    expect(wrapper.find('[role="tree"]').exists()).toBe(false)
  })

  it('shows the error and loads on retry', async () => {
    get.mockRejectedValueOnce(new Error('tree is down'))
    await show()
    expect(wrapper.text()).toContain('tree is down')
    await wrapper.findAll('button').find((b) => b.text() === en.llc.companyTree.retry)!.trigger('click')
    await flushPromises()
    expect(row('a').exists()).toBe(true)
  })
})
