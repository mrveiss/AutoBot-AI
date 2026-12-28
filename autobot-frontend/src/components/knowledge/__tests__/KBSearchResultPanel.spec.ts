// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** KBSearchResultPanel (#3296 / #18244): ranked list, keyboard navigation, the document pane beside it. */
import { describe, it, expect, vi, beforeAll } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import KBSearchResultPanel from '../KBSearchResultPanel.vue'

beforeAll(() => {
  // jsdom has no layout, so no scrollIntoView
  Element.prototype.scrollIntoView = vi.fn()
})

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const hit = (id: string, title: string, score: number, content = 'body text') => ({
  score,
  highlights: [`about ${title}`],
  document: { id, title, content, category: 'docs', type: 'text', metadata: {} },
})
const RESULTS = [hit('1', 'Alpha', 0.9), hit('2', 'Beta', 0.65)]

const mountPanel = (props: Record<string, unknown> = {}) => {
  const repository = { getDocument: vi.fn().mockResolvedValue({ content: 'the full alpha document' }) }
  const w = mount(KBSearchResultPanel, {
    props: { results: RESULTS as never, query: 'alpha', loading: false, repository: repository as never, ...props },
    global: { plugins: [i18n] },
  })
  return { w, repository }
}

describe('KBSearchResultPanel', () => {
  it('lists the ranked hits with title, score and a highlighted snippet', () => {
    const { w } = mountPanel()
    expect(w.findAll('[role="option"]')).toHaveLength(2)
    expect(w.findAll('.result-title').map((t) => t.text())).toEqual(['Alpha', 'Beta'])
    expect(w.text()).toContain('90%')
    expect(w.get('.result-snippet').html()).toContain('<mark class="kb-highlight">Alpha</mark>')
  })

  it('names the other documents that hold the same passage (#24060)', () => {
    const copy = { ...hit('3', 'Gamma', 0.5), also_in: [{ id: 'b', title: 'Second copy' }] }
    const rag = { ...hit('4', 'Delta', 0.4), metadata: { also_in: [{ id: 'c', title: 'Third copy' }] } }
    const { w } = mountPanel({ results: [copy, rag] })
    const notes = w.findAll('[data-testid="result-also-in"]').map((n) => n.text())
    expect(notes).toEqual(['Also in: Second copy', 'Also in: Third copy'])
  })

  it('arrow keys move the selection; Enter emits select; Escape emits close', async () => {
    const { w } = mountPanel()
    const root = w.get('[role="region"]')
    await root.trigger('keydown', { key: 'ArrowDown' })
    await flushPromises()
    expect(w.findAll('[role="option"]')[0].attributes('aria-selected')).toBe('true')
    await root.trigger('keydown', { key: 'ArrowDown' })
    await flushPromises()
    expect(w.findAll('[role="option"]')[1].attributes('aria-selected')).toBe('true')
    const before = w.emitted('select')!.length
    await root.trigger('keydown', { key: 'Enter' })
    const selects = w.emitted('select')!
    expect(selects).toHaveLength(before + 1)
    expect(selects[before]).toEqual(selects[before - 1])
    await root.trigger('keydown', { key: 'Escape' })
    expect(w.emitted('close')).toHaveLength(1)
  })

  it('Enter on the focused Close button is left to the button, not turned into an open-result', async () => {
    const { w } = mountPanel()
    await w.get('[role="region"]').trigger('keydown', { key: 'ArrowDown' })
    await flushPromises()
    const close = w.get('.panel-header button')
    const before = w.emitted('select')?.length ?? 0
    await close.trigger('keydown', { key: 'Enter' })
    expect(w.emitted('select')?.length ?? 0).toBe(before)
  })

  it('selecting a short hit fetches the full document and shows it in the pane', async () => {
    const { w, repository } = mountPanel()
    await w.findAll('[role="option"]')[0].trigger('click')
    await flushPromises()
    expect(repository.getDocument).toHaveBeenCalledWith('1')
    expect(w.get('.viewer-content').text()).toBe('the full alpha document')
  })

  it('shows the empty message with the query, and the close button emits close', async () => {
    const { w } = mountPanel({ results: [] })
    expect(w.get('.empty-state').text()).toContain('No results for "alpha"')
    await w.get('button[aria-label="Close search results"]').trigger('click')
    expect(w.emitted('close')).toHaveLength(1)
  })

  it('shows the loading skeleton while searching', () => {
    const { w } = mountPanel({ loading: true })
    expect(w.find('[aria-busy="true"]').exists()).toBe(true)
    expect(w.text()).toContain('Searching…')
  })

  describe('similar documents (#22742)', () => {
    const similar = hit('9', 'Gamma', 0.5, 'short')
    const open = async (w: ReturnType<typeof mountPanel>['w']) => {
      await w.findAll('[role="option"]')[0].trigger('click')
      await flushPromises()
      const openButton = w.findAll('button').find((b) => b.text().includes('Open'))!
      await openButton.trigger('click')
      await flushPromises()
    }
    const mountWithSimilar = () => {
      const repository = {
        getSimilarDocuments: vi.fn().mockResolvedValue([similar]),
        getDocument: vi.fn(async (id: string) => ({ content: id === '9' ? 'the gamma document' : 'the full alpha document' })),
      }
      const w = mount(KBSearchResultPanel, {
        props: { results: RESULTS as never, query: 'alpha', loading: false, repository: repository as never },
        global: { plugins: [i18n] },
      })
      return { w, repository }
    }

    it('a failed document load says so instead of passing the excerpt off as the document', async () => {
      const { w, repository } = mountWithSimilar()
      await w.findAll('[role="option"]')[0].trigger('click')
      await flushPromises()
      expect(w.find('[data-testid="doc-load-error"]').exists()).toBe(false) // the ranked document loaded
      repository.getDocument.mockRejectedValueOnce(new Error('down')) // only the similar hit's load fails
      await w.findAll('button').find((b) => b.text().includes('Open'))!.trigger('click')
      await flushPromises()
      expect(w.find('[data-testid="doc-load-error"]').exists()).toBe(true)
      expect(w.get('.viewer-content').text()).toBe('short') // the excerpt is shown, flagged as such
      // The notice shares the viewer's grid cell: the panel body keeps exactly two columns' worth of children.
      expect(w.get('.panel-body').element.children).toHaveLength(2)
      expect(w.get('[data-testid="viewer-column"]').find('[data-testid="doc-load-error"]').exists()).toBe(true)
      await w.findAll('[role="option"]')[0].trigger('click') // back to the ranked hit: a successful load clears it
      await flushPromises()
      expect(w.find('[data-testid="doc-load-error"]').exists()).toBe(false)
    })

    it('opens a similar hit outside the ranked results and shows its document', async () => {
      const { w, repository } = mountWithSimilar()
      await open(w)
      expect(repository.getDocument).toHaveBeenCalledWith('9')
      expect(w.get('.viewer-title').text()).toContain('Gamma')
      expect(w.get('.viewer-content').text()).toBe('the gamma document')
    })

    it('re-clicking the selected ranked hit shows the ranked document again', async () => {
      const { w } = mountWithSimilar()
      await open(w)
      await w.findAll('[role="option"]')[0].trigger('click')
      await flushPromises()
      expect(w.get('.viewer-title').text()).toContain('Alpha')
      expect(w.get('.viewer-content').text()).toBe('the full alpha document')
    })

    it('ArrowUp at the first hit also brings the ranked document back', async () => {
      const { w } = mountWithSimilar()
      await open(w)
      await w.get('[role="region"]').trigger('keydown', { key: 'ArrowUp' })
      await flushPromises()
      expect(w.get('.viewer-title').text()).toContain('Alpha')
    })

    it('a new result list clears the opened similar document', async () => {
      const { w } = mountWithSimilar()
      await open(w)
      await w.setProps({ results: [hit('3', 'Delta', 0.8)] as never })
      await flushPromises()
      expect(w.find('.viewer-title').exists()).toBe(false)
      expect(w.text()).not.toContain('the gamma document')
    })

    it('a document load that settles after the viewer was reset does not refill it', async () => {
      let settle: (v: unknown) => void = () => {}
      const { w, repository } = mountWithSimilar()
      repository.getDocument.mockImplementationOnce(() => new Promise((res) => { settle = res }))
      await w.findAll('[role="option"]')[0].trigger('click')
      await w.setProps({ results: [] as never })
      settle({ content: 'late stale text' })
      await flushPromises()
      // Asserted before anything else resets the viewer, so only the request guard can keep it empty.
      expect((w.vm as unknown as { viewerContent: string }).viewerContent).toBe('')
      await w.setProps({ results: RESULTS as never })
      expect(w.text()).not.toContain('late stale text')
    })
  })
})
