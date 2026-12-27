// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The note under the two access fields used to say "Visible to all users Only visible to you" (#24010).
import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { useKnowledgeUploadFeedback } from '@/composables/knowledge/useKnowledgeUploadFeedback'
import KnowledgeUploadText from './KnowledgeUploadText.vue'

vi.mock('@/models/controllers', () => ({ useKnowledgeController: () => ({ addTextDocument: vi.fn() }) }))

describe('KnowledgeUploadText', () => {
  it('explains both access fields and makes no claim about who can see this entry', () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
    const text = mount(KnowledgeUploadText, {
      props: { feedback: useKnowledgeUploadFeedback() },
      global: { plugins: [pinia, i18n] },
    }).text()
    expect(text).toContain('Controls which users and systems can access this knowledge')
    expect(text).toContain('Controls who can discover and view this knowledge')
    expect(text).not.toMatch(/visible to/i)
  })
})
