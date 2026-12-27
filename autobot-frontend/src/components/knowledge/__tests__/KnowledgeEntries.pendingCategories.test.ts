// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The rows of the Manage table are on screen while the categories are still being read (#22501).
import { expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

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

const entry = { id: 'e1', title: 'First entry', content: 'c', source: 's', category: 'a', type: 'document' }

it('renders the entries while the categories are pending', async () => {
  setActivePinia(createPinia())
  repository.getAllEntries.mockResolvedValue({ success: true, entries: [entry], truncated: false })
  repository.getCategories.mockReturnValue(new Promise(() => {}))
  const wrapper = mount(KnowledgeEntries, {
    global: {
      plugins: [createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })],
      stubs: {
        BaseTabs: { template: '<div><slot name="panel-manage" /></div>' },
        KnowledgeEntriesFilters: true,
        KnowledgeEntryDialog: true,
        BulkActionsToolbar: true,
        BulkEditModal: true,
        SourcePreviewPanel: true,
        DocumentExportModal: true,
        Icon: true,
      },
    },
  })
  await flushPromises()
  expect(repository.getCategories).toHaveBeenCalledOnce()
  expect(wrapper.getComponent(KnowledgeEntriesTable).text()).toContain('First entry')
  expect(wrapper.text()).not.toContain(en.knowledge.entries.loadingEntries)
})
