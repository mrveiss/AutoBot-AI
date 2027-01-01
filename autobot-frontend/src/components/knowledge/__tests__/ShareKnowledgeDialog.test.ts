// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The share dialog (#22023): a save never reads as "remove everyone", a discarded edit stays
// discarded, and adding is offered only where it changes who can see the entry.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import ShareKnowledgeDialog from '../ShareKnowledgeDialog.vue'

const apiCall = vi.hoisted(() => vi.fn())
const confirm = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { call: apiCall } }))
vi.mock('@/composables/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm }) }))

const found = { users: [{ id: 'u9', name: 'New Person', type: 'user' }], available: true }
/** The search answers; every name look-up stays open, as on a slow server. */
const namesNeverArrive = (_method: string, _path: string, options?: { query?: { q?: string } }) =>
  options?.query?.q ? Promise.resolve(found) : new Promise(() => {})

const open = (props: Record<string, unknown> = {}) =>
  mount(ShareKnowledgeDialog, {
    props: { isOpen: true, factId: 'f1', factTitle: 't', currentUsers: ['u1'], currentGroups: ['g1'], visibility: 'shared', ...props },
    global: {
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: { teleport: true, Icon: true },
    },
  })

async function addPerson(wrapper: ReturnType<typeof open>) {
  await wrapper.get('#share-search').setValue('new')
  await flushPromises()
  await wrapper.get('.search-result-item').trigger('click')
}

const saveButton = (wrapper: ReturnType<typeof open>) =>
  wrapper.findAll('button').find((b) => b.text() === en.knowledge.share.saveChanges)

beforeEach(() => {
  vi.clearAllMocks()
  apiCall.mockImplementation(namesNeverArrive)
})

describe('ShareKnowledgeDialog (#22023)', () => {
  it('a save made before the names arrive keeps everyone already listed', async () => {
    const wrapper = open()
    await addPerson(wrapper)
    await saveButton(wrapper)!.trigger('click')
    expect(wrapper.emitted('save')).toEqual([[['u1', 'u9'], ['g1']]])
  })

  it('a discarded edit is gone when the dialog is opened again', async () => {
    const wrapper = open()
    await addPerson(wrapper)
    await wrapper.setProps({ isOpen: false })
    await wrapper.setProps({ isOpen: true })
    expect(wrapper.findAll('.access-item')).toHaveLength(2)
    expect(saveButton(wrapper)!.attributes('disabled')).toBeDefined()
  })

  it('offers no adding where naming someone changes nothing', () => {
    const wrapper = open({ visibility: 'organization', currentUsers: [], currentGroups: [] })
    expect(wrapper.find('#share-search').exists()).toBe(false)
    expect(saveButton(wrapper)).toBeUndefined()
    expect(wrapper.text()).toContain(en.knowledge.share.scope.organization)
    expect(wrapper.text()).not.toContain(en.knowledge.share.noAccess)
  })
})
