// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #20770: run-history requests are sequence-guarded and a failed load shows an error, not "no runs".

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { defineComponent } from 'vue'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const get = vi.fn()
const post = vi.fn()

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get, post }) }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() }),
}))

import RoutinesView from '../RoutinesView.vue'

interface Deferred {
  resolve: (v: unknown) => void
  reject: (e: unknown) => void
  promise: Promise<unknown>
}

function deferred(): Deferred {
  let resolve!: (v: unknown) => void
  let reject!: (e: unknown) => void
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { resolve, reject, promise }
}

const slotStub = defineComponent({ template: '<div><slot /></div>' })
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

interface Vm {
  openHistory: (r: { id: string; name: string }) => Promise<void>
  closeHistory: () => void
}

const A = { id: 'a', name: 'A' }
const B = { id: 'b', name: 'B' }
const run = (id: string) => ({ id, routine_id: 'x', status: 'succeeded', created_at: '2026-01-01T00:00:00Z' })

async function mountView() {
  get.mockImplementation((url: string) => (url.endsWith('/runs') ? new Promise(() => {}) : Promise.resolve([])))
  const wrapper = mount(RoutinesView, {
    props: { companyId: 'c1' },
    global: {
      plugins: [i18n],
      stubs: { BaseDrawer: slotStub, BaseModal: slotStub, SchedulePickerField: true, 'router-link': true },
    },
  })
  await flushPromises()
  return wrapper
}

describe('RoutinesView run history (#20770)', () => {
  beforeEach(() => {
    get.mockReset()
    post.mockReset()
  })

  it('discards a stale response and keeps historyLoading until the current request ends', async () => {
    const wrapper = await mountView()
    const first = deferred()
    const second = deferred()
    get.mockReset()
    get.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
    const vm = wrapper.vm as unknown as Vm
    void vm.openHistory(A)
    void vm.openHistory(B)
    first.resolve([run('stale')])
    await flushPromises()
    expect(wrapper.text()).toContain('Loading runs')
    expect(wrapper.html()).not.toContain('run-item')
    second.resolve([run('fresh')])
    await flushPromises()
    expect(wrapper.findAll('.run-item')).toHaveLength(1)
  })

  it('discards the response of a closed-and-reopened same routine', async () => {
    const wrapper = await mountView()
    const first = deferred()
    const second = deferred()
    get.mockReset()
    get.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
    const vm = wrapper.vm as unknown as Vm
    void vm.openHistory(A)
    vm.closeHistory()
    void vm.openHistory(A)
    first.resolve([run('stale'), run('stale2')])
    await flushPromises()
    expect(wrapper.html()).not.toContain('run-item')
    second.resolve([run('fresh')])
    await flushPromises()
    expect(wrapper.findAll('.run-item')).toHaveLength(1)
  })

  it('shows the error state, not the empty state, when the request fails', async () => {
    const wrapper = await mountView()
    get.mockReset()
    get.mockRejectedValueOnce(new Error('boom'))
    await (wrapper.vm as unknown as Vm).openHistory(A)
    await flushPromises()
    expect(wrapper.text()).toContain('Failed to load run history.')
    expect(wrapper.text()).not.toContain('No runs yet.')
  })
})
