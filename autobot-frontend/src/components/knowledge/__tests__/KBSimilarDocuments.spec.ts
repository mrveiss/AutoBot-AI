// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** KBSimilarDocuments (#18751): the similar-documents list under the open document, in its four states. */
import { describe, it, expect, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import KBSimilarDocuments from '../KBSimilarDocuments.vue'
import KBSearchDocViewer from '../KBSearchDocViewer.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const hit = (id: string, title: string) => ({
  score: 0.7,
  highlights: [],
  document: { id, title, content: 'c', category: 'docs', type: 'text', metadata: {} },
})

const mountList = (getSimilarDocuments: ReturnType<typeof vi.fn>, documentId = 'doc-1') =>
  mount(KBSimilarDocuments, {
    props: { documentId, repository: { getSimilarDocuments } as never },
    global: { plugins: [i18n] },
  })

describe('KBSimilarDocuments', () => {
  it('shows a loading state, then the titles with an Open link that emits the hit', async () => {
    const get = vi.fn().mockResolvedValue([hit('a', 'Alpha'), hit('b', 'Beta')])
    const w = mountList(get)
    expect(w.text()).toContain('Finding similar documents…')
    await flushPromises()
    expect(get).toHaveBeenCalledWith('doc-1', 5)
    expect(w.text()).toContain('Similar documents')
    const rows = w.findAll('li').map((li) => li.text())
    expect(rows[0]).toContain('Alpha')
    expect(rows[1]).toContain('Beta')
    await w.findAll('button')[1].trigger('click')
    expect(w.emitted('open')![0][0]).toMatchObject({ document: { id: 'b' } })
  })

  it('says so when nothing is similar, instead of an empty list', async () => {
    const w = mountList(vi.fn().mockResolvedValue([]))
    await flushPromises()
    expect(w.text()).toContain('No similar documents found.')
    expect(w.find('[data-testid="similar-documents"]').exists()).toBe(false)
  })

  it('shows a failed load as an error with Try again, which asks again', async () => {
    const get = vi.fn().mockRejectedValueOnce(new Error('boom')).mockResolvedValueOnce([hit('a', 'Alpha')])
    const w = mountList(get)
    await flushPromises()
    expect(w.text()).toContain('Similar documents could not be loaded.')
    expect(w.text()).not.toContain('No similar documents found.')
    await w.findAll('button').find((b) => b.text() === 'Try again')!.trigger('click')
    await flushPromises()
    expect(get).toHaveBeenCalledTimes(2)
    expect(w.text()).toContain('Alpha')
  })

  it('asks again when the document changes', async () => {
    const get = vi.fn().mockResolvedValue([])
    const w = mountList(get)
    await flushPromises()
    await w.setProps({ documentId: 'doc-2' })
    expect(get).toHaveBeenLastCalledWith('doc-2', 5)
  })
})

describe('KBSearchDocViewer similar documents (#18751)', () => {
  it('lists the similar documents of the shown document and re-emits Open', async () => {
    const get = vi.fn().mockResolvedValue([hit('z', 'Zeta')])
    const w = mount(KBSearchDocViewer, {
      props: {
        result: hit('doc-1', 'Alpha') as never,
        content: 'text',
        query: 'q',
        loading: false,
        repository: { getSimilarDocuments: get } as never,
      },
      global: { plugins: [i18n], stubs: { KnowledgeShareAction: true } },
    })
    await flushPromises()
    expect(get).toHaveBeenCalledWith('doc-1', 5)
    await w.findAll('button').find((b) => b.text() === 'Open')!.trigger('click')
    expect(w.emitted('open-similar')![0][0]).toMatchObject({ document: { id: 'z' } })
  })
})
