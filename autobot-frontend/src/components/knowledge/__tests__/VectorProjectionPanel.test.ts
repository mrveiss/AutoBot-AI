// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The explorer's map of a collection (#17570): its states, the list that serves the keyboard, and a
 * search result opened straight into its neighbours. The drawing itself is stubbed.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const apiClient = { get: vi.fn(), post: vi.fn() }
vi.mock('@/plugins/api', () => ({ useApiClient: () => apiClient }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }),
}))

import VectorProjectionPanel from '../VectorProjectionPanel.vue'
import ChromaDBExplorer from '../ChromaDBExplorer.vue'

const texts = en.knowledge.chromaExplorer.map

function point(id: string, x: number) {
  return { id, x, y: x, preview: `text of ${id}`, metadata: { category: id } }
}

function answer(points: ReturnType<typeof point>[], total = points.length) {
  return { points, sample_size: points.length, sample_cap: 500, total, min_points: 3 }
}

const three = answer([point('a', 0), point('b', 1), point('c', 2)])

function i18n() {
  return createI18n({ legacy: false, locale: 'en', messages: { en } })
}

function panel(focus?: { id: string }) {
  return mount(VectorProjectionPanel, {
    props: { collection: 'kb', focus },
    global: { plugins: [i18n()], stubs: { VectorScatter: true } },
  })
}

async function drawn(reply: unknown) {
  apiClient.post.mockResolvedValue(reply)
  const wrapper = panel()
  await wrapper.get('[data-testid="show-map"]').trigger('click')
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  apiClient.get.mockReset()
  apiClient.post.mockReset()
  apiClient.get.mockResolvedValue({
    neighbours: [{ id: 'b', preview: 'text of b', metadata: {}, distance: 0.25 }],
  })
})

describe('VectorProjectionPanel states', () => {
  it('asks for nothing until the map is wanted', () => {
    const wrapper = panel()
    expect(apiClient.post).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="map-point"]').exists()).toBe(false)
  })

  it('says the map is still being calculated', async () => {
    apiClient.post.mockReturnValue(new Promise(() => {}))
    const wrapper = panel()
    await wrapper.get('[data-testid="show-map"]').trigger('click')
    expect(wrapper.get('[data-testid="map-loading"]').text()).toContain(texts.computing)
  })

  it('tells an empty collection from one too small to draw', async () => {
    const empty = await drawn(answer([], 0))
    expect(empty.get('[data-testid="map-empty"]').text()).toContain(texts.emptyCollection)

    const small = await drawn({ ...answer([], 2), sample_size: 2 })
    expect(small.get('[data-testid="map-empty"]').text()).toContain('at least 3')
    expect(small.find('[data-testid="map-point"]').exists()).toBe(false)
  })

  it('shows an error and no stale points', async () => {
    const wrapper = await drawn(three)
    apiClient.post.mockRejectedValue(new Error('down'))
    await wrapper.get('[data-testid="show-map"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="map-failed"]').text()).toContain(texts.failed)
    expect(wrapper.find('[data-testid="map-point"]').exists()).toBe(false)
  })

  it('states the sample, and lists every point as a button that opens its neighbours', async () => {
    const wrapper = await drawn(three)
    expect(wrapper.get('[data-testid="map-sample"]').text()).toContain('Showing 3 of 3')

    const buttons = wrapper.findAll('button[data-testid="map-point"]')
    expect(buttons).toHaveLength(3)
    await buttons[0].trigger('click')
    await flushPromises()

    expect(apiClient.get).toHaveBeenCalledWith('/api/knowledge/chroma/collections/kb/documents/a/neighbours?k=10')
    expect(buttons[0].attributes('aria-pressed')).toBe('true')
    expect(wrapper.get('[data-testid="neighbour"]').text()).toContain('0.2500')
  })

  it('says when the neighbours cannot be loaded', async () => {
    apiClient.get.mockRejectedValue(new Error('404'))
    const wrapper = panel({ id: 'gone' })
    await flushPromises()
    expect(wrapper.get('[data-testid="near-failed"]').text()).toContain(texts.nearFailed)
  })
})

describe('a search result', () => {
  it('opens straight into its neighbours, and a quarantined one offers no such button', async () => {
    apiClient.get.mockImplementation(async (url: string) => {
      if (url.endsWith('/collections')) return { success: true, data: [{ name: 'kb', count: 2, metadata: null }] }
      if (url.includes('/neighbours')) return { neighbours: [] }
      return { success: true, total: 0, data: { ids: [], documents: [], metadatas: [], embedding_dim: null } }
    })
    apiClient.post.mockResolvedValue({
      success: true,
      data: [
        { id: 'good', document: 'a', metadata: null, distance: 0.1, quarantined: false },
        { id: 'held', document: 'b', metadata: null, distance: 0.2, quarantined: true },
      ],
    })
    const wrapper = mount(ChromaDBExplorer, { global: { plugins: [i18n()] } })
    await flushPromises()
    await wrapper.find('.collection-item, .collections-list button').trigger('click')
    await wrapper.find('.search-input').setValue('q')
    await wrapper.find('.search-btn').trigger('click')
    await flushPromises()

    const similar = wrapper.findAll('[data-testid="show-similar"]')
    expect(similar).toHaveLength(1)
    await similar[0].trigger('click')
    await flushPromises()

    expect(apiClient.get).toHaveBeenCalledWith('/api/knowledge/chroma/collections/kb/documents/good/neighbours?k=10')
    expect(wrapper.get('[data-testid="neighbours"]').text()).toContain(texts.noNeighbours)
  })
})
