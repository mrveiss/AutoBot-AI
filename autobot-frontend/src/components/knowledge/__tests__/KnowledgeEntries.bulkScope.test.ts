// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Bulk visibility change from the Manage table to the server (#24493): the real toolbar,
// dialog and selector; only the network is faked.
import { expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import apiClient from '@/utils/ApiClient'

const repository = vi.hoisted(() => ({ getAllEntries: vi.fn(), getCategories: vi.fn() }))
vi.mock('@/models/repositories/KnowledgeRepository', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/models/repositories/KnowledgeRepository')>()),
  knowledgeRepository: repository,
}))
vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => ({ query: { tab: 'manage' } }),
}))

import KnowledgeEntries from '../KnowledgeEntries.vue'
import KnowledgeEntriesTable from '../KnowledgeEntriesTable.vue'
import BulkEditModal from '../modals/BulkEditModal.vue'

const entry = (id: string) => ({
  id,
  title: id,
  content: 'c',
  source: 's',
  category: 'a',
  type: 'document',
  tags: [],
})

it('writes the chosen scope and teams to every selected entry', async () => {
  setActivePinia(createPinia())
  repository.getAllEntries.mockResolvedValue({
    success: true,
    entries: [entry('e1'), entry('e2')],
    truncated: false,
  })
  repository.getCategories.mockResolvedValue({ success: true, categories: [] })
  const call = vi
    .spyOn(apiClient, 'call')
    .mockImplementation((async (method: string) =>
      method === 'get' ? [{ id: 't1', name: 'Platform' }] : {}) as never)
  const wrapper = mount(KnowledgeEntries, {
    global: {
      plugins: [
        createI18n({
          legacy: false,
          locale: 'en',
          messages: { en },
          missingWarn: false,
          fallbackWarn: false,
        }),
      ],
      stubs: {
        BaseTabs: { template: '<div><slot name="panel-manage" /></div>' },
        BaseModal: { template: '<div><slot /><slot name="actions" /></div>' },
        KnowledgeEntriesFilters: true,
        KnowledgeEntryDialog: true,
        SourcePreviewPanel: true,
        DocumentExportModal: true,
        Icon: true,
      },
    },
  })
  await flushPromises()
  const table = wrapper.getComponent(KnowledgeEntriesTable)
  table.vm.$emit('toggle', entry('e1'))
  table.vm.$emit('toggle', entry('e2'))
  await flushPromises()

  await wrapper.get('.change-scope').trigger('click')
  await flushPromises()
  await wrapper.get('#scope-select').setValue('group')
  await wrapper.get('.group-item input').setValue(true)
  const dialog = wrapper.getComponent(BulkEditModal)
  const confirm = dialog
    .findAll('button')
    .filter((b) => b.text() === en.knowledge.modals.bulkEdit.changeScope)
  await confirm[0].trigger('click')
  await flushPromises()

  const writes = call.mock.calls.filter(([method]) => method === 'put')
  expect(writes).toEqual(
    ['e1', 'e2'].map((id) => [
      'put',
      '/api/knowledge/collaboration/facts/{fact_id}/permissions',
      { path: { fact_id: id }, body: { visibility: 'group', group_ids: ['t1'] } },
    ]),
  )
})
