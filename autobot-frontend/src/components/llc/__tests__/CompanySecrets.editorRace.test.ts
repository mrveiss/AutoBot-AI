// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #20770: a save completing after the editor was dismissed and reopened must not close the new editor.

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
vi.mock('@/stores/useLlcCompanyStore', () => ({ useLlcCompanyStore: () => ({ companies: [], hasCompanies: true, selectCompany: vi.fn() }) }))
vi.mock('vue-router', async (importOriginal) => ({ ...(await importOriginal<typeof import('vue-router')>()), useRouter: () => ({ push: vi.fn() }) }))

import CompanySecrets from '../CompanySecrets.vue'

const slotStub = defineComponent({ template: '<div><slot /></div>' })
const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

interface Vm {
  editorOpen: boolean
  saving: boolean
  form: { name: string; value: string }
  openCreate: () => void
  closeEditor: () => void
  submitEditor: () => Promise<void>
}

function mountView() {
  get.mockResolvedValue([])
  return mount(CompanySecrets, {
    props: { companyId: 'c1' },
    global: { plugins: [i18n], stubs: { BaseModal: slotStub, LlcBreadcrumb: true } },
  })
}

describe('CompanySecrets editor session (#20770)', () => {
  beforeEach(() => {
    get.mockReset()
    post.mockReset()
  })

  it('a stale save completion neither closes the reopened editor nor clears its saving state', async () => {
    const wrapper = mountView()
    await flushPromises()
    const vm = wrapper.vm as unknown as Vm
    let finish!: (v: unknown) => void
    post.mockReturnValueOnce(new Promise(res => (finish = res)))
    vm.openCreate()
    vm.form = { name: 'k', value: 'v' }
    const first = vm.submitEditor()
    vm.closeEditor()
    vm.openCreate()
    vm.form = { name: 'new', value: 'typed' }
    post.mockReturnValueOnce(new Promise(() => {}))
    void vm.submitEditor()
    expect(vm.saving).toBe(true)
    finish({})
    await first
    await flushPromises()
    expect(vm.editorOpen).toBe(true)
    expect(vm.form.name).toBe('new')
    expect(vm.saving).toBe(true)
  })

  it('a stale save completion leaves the reopened editor submittable', async () => {
    const wrapper = mountView()
    await flushPromises()
    const vm = wrapper.vm as unknown as Vm
    let finish!: (v: unknown) => void
    post.mockReturnValueOnce(new Promise(res => (finish = res)))
    vm.openCreate()
    const first = vm.submitEditor()
    vm.closeEditor()
    vm.openCreate()
    finish({})
    await first
    await flushPromises()
    expect(vm.editorOpen).toBe(true)
    expect(vm.saving).toBe(false)
  })
})
