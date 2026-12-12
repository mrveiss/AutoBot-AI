// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** KBSearchResultPanel (#22742): opening a similar hit shows that document in the viewer. */
import { describe, it, expect, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import KBSearchResultPanel from '../KBSearchResultPanel.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const long = (word: string) => `${word} `.repeat(120)
const hit = (id: string, title: string, content: string) => ({
  score: 0.7,
  highlights: [],
  document: { id, title, content, category: 'docs', type: 'text', metadata: {} },
})

describe('KBSearchResultPanel similar documents', () => {
  it('opens a similar hit that is not in the ranked results, loading its text like a ranked pick', async () => {
    const repository = {
      getSimilarDocuments: vi.fn().mockResolvedValue([hit('b', 'Beta doc', 'short')]),
      getDocument: vi.fn().mockResolvedValue({ id: 'b', content: long('betatext') }),
    }
    const w = mount(KBSearchResultPanel, {
      props: { results: [hit('a', 'Alpha doc', long('alphatext'))], query: 'q', loading: false, repository: repository as never },
      global: { plugins: [i18n] },
    })
    await w.find('li[role="option"]').trigger('click')
    await flushPromises()
    expect(w.find('.viewer-title').text()).toContain('Alpha doc')
    expect(w.find('.viewer-content').text()).toContain('alphatext')

    const open = w.findAll('button').find((b) => b.text().includes('Open'))!
    await open.trigger('click')
    await flushPromises()

    expect(repository.getDocument).toHaveBeenCalledWith('b')
    expect(w.find('.viewer-title').text()).toContain('Beta doc')
    expect(w.find('.viewer-content').text()).toContain('betatext')
    expect(w.find('.viewer-content').text()).not.toContain('alphatext')
  })
})
