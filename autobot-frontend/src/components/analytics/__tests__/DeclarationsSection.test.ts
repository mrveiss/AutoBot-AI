// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * DeclarationsSection component tests (#5369)
 */

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import DeclarationsSection from '../DeclarationsSection.vue'
import { DECLARATION_TYPES, useDeclarationPages, type DeclarationType } from '@/composables/analytics/useDeclarationPages'

interface Declaration {
  name: string
  file_path: string
  line_number: number
  is_exported: boolean
  type: DeclarationType
}

const i18n = createI18n({
  legacy: false,
  locale: 'en',
  messages: {
    en: {
      analytics: {
        truncation: {
          showingOf: 'Showing {shown} of {total}',
          showMore: 'Show {count} more',
          serverLimited: 'Showing the top {shown} of {total}. The server limits this list.',
        },
        declarations: {
          title: 'Declarations',
          total: 'Total',
          exported: 'exported',
          exporting: 'Reading the whole list',
          emptyMessage: 'No declarations detected',
          types: {
            function: 'Functions',
            class: 'Classes',
            method: 'Methods',
            variable: 'Variables',
            constant: 'Constants',
            interface: 'Interfaces',
            type: 'Types',
          },
        },
        codebase: {
          actions: {
            exportMarkdown: 'Export Markdown',
            exportJson: 'Export JSON',
            loading: 'Loading...',
          },
        },
      },
    },
  },
})

/** A pages object that holds `declarations`; without a source it requests nothing. */
const pagesOf = (declarations: Declaration[], totals: Partial<Record<DeclarationType, number>> = {}) => {
  const pages = useDeclarationPages(() => '')
  const held = (type: DeclarationType) => declarations.filter((d) => d.type === type)
  const count = (type: DeclarationType) => (type in totals ? Number(totals[type]) : held(type).length)
  for (const type of DECLARATION_TYPES) Object.assign(pages.groups[type], { rows: held(type), loaded: true })
  pages.totals.value = {
    total: DECLARATION_TYPES.reduce((sum, type) => sum + count(type), 0),
    functions: count('function'),
    classes: count('class'),
    variables: count('variable'),
  }
  return pages
}

const mountSection = (declarations: Declaration[] = [], loading = false, pages = pagesOf(declarations)) =>
  mount(DeclarationsSection, {
    props: { pages, loading },
    global: {
      plugins: [i18n],
      stubs: { EmptyState: { template: '<div class="empty-state" />' } },
    },
  })

const makeDecl = (overrides: Partial<Declaration> = {}): Declaration => ({
  name: 'myFunc',
  file_path: 'src/x.ts',
  line_number: 10,
  is_exported: false,
  type: 'function',
  ...overrides,
})

describe('DeclarationsSection (#5369)', () => {
  describe('rendering branches', () => {
    it('renders empty state when no declarations', () => {
      const w = mountSection([])
      expect(w.find('.empty-state').exists()).toBe(true)
      expect(w.find('.section-content').exists()).toBe(false)
    })

    it('renders the loading state when loading with no declarations', () => {
      const w = mountSection([], true)
      expect(w.find('[data-testid="section-loading"]').exists()).toBe(true)
      expect(w.find('.section-content').exists()).toBe(false)
    })

    it('keeps the declarations on screen while they load again', () => {
      const w = mountSection([makeDecl()], true)
      expect(w.find('.section-content').exists()).toBe(true)
      expect(w.find('[data-testid="section-loading"]').exists()).toBe(false)
    })

    it('renders summary cards + accordion when populated', () => {
      const w = mountSection([makeDecl()])
      expect(w.find('.section-content').exists()).toBe(true)
      expect(w.find('.summary-cards').exists()).toBe(true)
    })
  })

  describe('type grouping', () => {
    it('creates one summary card per type that has declarations', () => {
      const items = [
        makeDecl({ type: 'function', name: 'f1' }),
        makeDecl({ type: 'function', name: 'f2' }),
        makeDecl({ type: 'class', name: 'C1' }),
        makeDecl({ type: 'variable', name: 'v1' }),
      ]
      const w = mountSection(items)
      // Total card + 3 type cards = 4
      expect(w.findAll('.summary-card').length).toBe(4)
    })

    it('totals to the full declaration count', () => {
      const items = [
        makeDecl({ type: 'function', name: 'f1' }),
        makeDecl({ type: 'class', name: 'C1' }),
      ]
      const w = mountSection(items)
      expect(w.find('.summary-card.total .summary-value').text()).toBe('2')
    })

    it('shows exported badge when group has exported declarations', () => {
      const items = [makeDecl({ is_exported: true, type: 'function' })]
      const w = mountSection(items)
      // Header badge should be rendered
      expect(w.find('.export-badge').exists()).toBe(true)
    })
  })

  describe('totals (#24627)', () => {
    it('counts by the totals of the source, not by the rows held', () => {
      const w = mountSection([], false, pagesOf([makeDecl()], { function: 175000, class: 3 }))
      expect(w.find('.summary-card.total .summary-value').text()).toBe((175003).toLocaleString())
      expect(w.findAll('.header-count')[0].text()).toBe(`(${(175000).toLocaleString()})`)
    })

    it('says no exported count for a type held in part', () => {
      const w = mountSection([], false, pagesOf([makeDecl({ is_exported: true })], { function: 2 }))
      const pages = w.props('pages')
      pages.groups.function.nextOffset = 1
      return w.vm.$nextTick().then(() => expect(w.find('.header-badges .export-badge').exists()).toBe(false))
    })
  })

  describe('export events', () => {
    it('emits export("md") on MD click', async () => {
      const w = mountSection([makeDecl()])
      const mdButton = w.findAll('.export-btn').find(b => b.text().includes('MD'))
      await mdButton!.trigger('click')
      expect(w.emitted('export')![0]).toEqual(['md'])
    })

    it('emits export("json") on JSON click', async () => {
      const w = mountSection([makeDecl()])
      const jsonButton = w.findAll('.export-btn').find(b => b.text().includes('JSON'))
      await jsonButton!.trigger('click')
      expect(w.emitted('export')![0]).toEqual(['json'])
    })
  })

  describe('show more (#12741)', () => {
    it('is a button that reveals the next rows and keeps the count accurate', async () => {
      const items = Array.from({ length: 35 }, (_, i) =>
        makeDecl({ type: 'function', name: `f${i}`, line_number: i }),
      )
      const w = mountSection(items)
      const header = w.find('.accordion-header')
      await header.trigger('click')
      const rows = () => w.findAll('.list-item')
      expect(rows()).toHaveLength(30)
      expect(w.find('[data-testid="truncation-count"]').text()).toBe('Showing 30 of 35')

      const button = w.find('[data-testid="truncation-show-more"]')
      expect(button.element.tagName).toBe('BUTTON')
      await button.trigger('click')

      expect(rows()).toHaveLength(35)
      // Everything is visible now, so the notice (and its button) is gone.
      expect(w.find('[data-testid="truncation-show-more"]').exists()).toBe(false)
    })
  })
})
