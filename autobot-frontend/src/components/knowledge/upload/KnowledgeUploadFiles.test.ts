// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The drop zone names every format that the file picker takes, recordings included (#24010).
import { expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { KNOWLEDGE_UPLOAD_ACCEPT, KNOWLEDGE_UPLOAD_EXTENSIONS } from '@/constants/knowledgeUpload'
import { useKnowledgeUploadFeedback } from '@/composables/knowledge/useKnowledgeUploadFeedback'
import KnowledgeUploadFiles from './KnowledgeUploadFiles.vue'

vi.mock('@/models/controllers', () => ({ useKnowledgeController: () => ({ loadCategories: vi.fn() }) }))
vi.mock('@/utils/ApiClient', () => ({
  default: { get: () => Promise.resolve({ document_max_bytes: 10, media_max_bytes: 99, media_extensions: ['.mp3'] }) },
}))

it('names every format that the file picker takes', async () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  const wrapper = mount(KnowledgeUploadFiles, {
    props: { feedback: useKnowledgeUploadFeedback(), accept: KNOWLEDGE_UPLOAD_ACCEPT },
    global: { plugins: [pinia, createI18n({ legacy: false, locale: 'en', messages: { en } })] },
  })
  await flushPromises()

  const accepted = wrapper.find('input[type="file"]').attributes('accept')!.split(',')
  expect(accepted).toEqual([...KNOWLEDGE_UPLOAD_EXTENSIONS, '.mp3'])
  const shown = accepted.map((ext) => ext.slice(1).toUpperCase()).join(', ')
  expect(wrapper.find('.file-drop-zone').text()).toContain(`Supported formats: ${shown}`)
})
