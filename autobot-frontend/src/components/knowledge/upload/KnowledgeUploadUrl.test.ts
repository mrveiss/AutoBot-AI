// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// A page of which only some parts are stored is not "imported" (#24026).
import { expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { useKnowledgeUploadFeedback } from '@/composables/knowledge/useKnowledgeUploadFeedback'
import KnowledgeUploadUrl from './KnowledgeUploadUrl.vue'

const addUrlDocument = vi.fn()
vi.mock('@/models/controllers', () => ({ useKnowledgeController: () => ({ addUrlDocument }) }))

it('keeps the address of a page stored in part, and clears it once the page is stored whole', async () => {
  const pinia = createPinia()
  setActivePinia(pinia)
  const feedback = useKnowledgeUploadFeedback()
  const wrapper = mount(KnowledgeUploadUrl, {
    props: { feedback },
    global: { plugins: [pinia, createI18n({ legacy: false, locale: 'en', messages: { en } })] },
  })
  const address = wrapper.find<HTMLInputElement>('input[type="url"]')
  const add = async (answer: object) => {
    addUrlDocument.mockResolvedValueOnce({ success: true, ...answer })
    await wrapper.findAll('button').at(-1)!.trigger('click')
    await flushPromises()
  }

  await address.setValue('https://example.invalid/page')
  await add({ status: 'partial', chunks_stored: 3, chunks_total: 9, reused_parts: 0 })
  expect(feedback.noticeMessage.value).toContain('Only 3 of 9 parts are stored')
  expect([feedback.successMessage.value, feedback.progress.show]).toEqual(['', false])
  expect(address.element.value).toBe('https://example.invalid/page')

  await add({ status: 'success', chunks_stored: 9, chunks_total: 9, reused_parts: 0 })
  expect([feedback.noticeMessage.value, feedback.successMessage.value]).toEqual(['', en.knowledge.upload.successUrlImported])
  expect(address.element.value).toBe('')
})
