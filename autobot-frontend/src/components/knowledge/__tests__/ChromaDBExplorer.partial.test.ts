// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
// #23872: a successful answer that carries `error` shows its data with a note that it is incomplete.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))

const apiClient = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
vi.mock('@/plugins/api', () => ({ useApiClient: () => apiClient }))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() }),
}))

import ChromaDBExplorer from '../ChromaDBExplorer.vue'

const NOTE = 'knowledge.chromaExplorer.incomplete'
const collections = (error?: string) => ({
  success: true,
  data: [{ name: 'kb', count: 1, metadata: null }, { name: 'other', count: 1, metadata: null }],
  error,
})
const documents = (id: string, error?: string) => ({
  success: true,
  total: 1,
  data: { ids: [id], documents: ['text'], metadatas: [{}], embedding_dim: 3 },
  error,
})
const hits = (error?: string) => ({ success: true, query: 'q', data: [{ id: 'hit', document: 'a', metadata: null, distance: 0.1 }], error })

const note = (wrapper: ReturnType<typeof mount>, where: string) => wrapper.find(`[data-testid="incomplete-${where}"]`)

/** Answers in turn for the collection list and for each collection's documents. */
function arrange(list: unknown[], docs: Record<string, unknown[]>): void {
  apiClient.get.mockImplementation(async (url: string) => {
    if (url.endsWith('/collections')) return list.length > 1 ? list.shift() : list[0]
    const name = url.split('/collections/')[1].split('/')[0]
    return docs[name].length > 1 ? docs[name].shift() : docs[name][0]
  })
}

async function show() {
  const wrapper = mount(ChromaDBExplorer, { global: { mocks: { $t: (key: string) => key } } })
  await flushPromises()
  return wrapper
}

async function open(wrapper: Awaited<ReturnType<typeof show>>, index = 0) {
  await wrapper.findAll('.collection-item, .collections-list button')[index].trigger('click')
  await flushPromises()
}

async function search(wrapper: Awaited<ReturnType<typeof show>>) {
  await wrapper.find('.search-input').setValue('q')
  await wrapper.find('.search-btn').trigger('click')
  await flushPromises()
}

beforeEach(() => {
  apiClient.get.mockReset()
  apiClient.post.mockReset()
})

describe('ChromaDBExplorer incomplete results (#23872)', () => {
  it('notes an incomplete collection list beside its data until a complete one arrives', async () => {
    arrange([collections('store unavailable'), collections()], {})
    const wrapper = await show()
    expect(note(wrapper, 'collections').text()).toContain(NOTE)
    expect(wrapper.text()).toContain('kb')
    await wrapper.find('.refresh-btn').trigger('click')
    await flushPromises()
    expect(note(wrapper, 'collections').exists()).toBe(false)
  })

  it('notes incomplete documents, and not on the next collection', async () => {
    arrange([collections()], { kb: [documents('doc-kb', 'store unavailable')], other: [documents('doc-other')] })
    const wrapper = await show()
    await open(wrapper, 0)
    expect(note(wrapper, 'documents').text()).toContain(NOTE)
    expect(wrapper.text()).toContain('doc-kb')
    await open(wrapper, 1)
    expect(note(wrapper, 'documents').exists()).toBe(false)
  })

  it('notes incomplete search results until a complete search or a cleared one', async () => {
    arrange([collections()], { kb: [documents('doc-kb')] })
    apiClient.post.mockResolvedValueOnce(hits('store unavailable')).mockResolvedValueOnce(hits())
    const wrapper = await show()
    await open(wrapper)
    await search(wrapper)
    expect(note(wrapper, 'search').text()).toContain(NOTE)
    expect(wrapper.text()).toContain('hit')
    await search(wrapper)
    expect(note(wrapper, 'search').exists()).toBe(false)
  })

  it('drops the search note with the results when they are cleared', async () => {
    arrange([collections()], { kb: [documents('doc-kb')] })
    apiClient.post.mockResolvedValue(hits('store unavailable'))
    const wrapper = await show()
    await open(wrapper)
    await search(wrapper)
    await wrapper.find('.clear-btn').trigger('click')
    expect(note(wrapper, 'search').exists()).toBe(false)
  })

  it('keeps the note through a failed reload, and drops it after the complete one', async () => {
    arrange([collections('store unavailable'), { success: false, data: null, error: 'down' }, collections()], {})
    const wrapper = await show()
    const reload = async () => {
      await wrapper.find('.refresh-btn').trigger('click')
      await flushPromises()
    }
    await reload()
    expect(note(wrapper, 'collections').exists()).toBe(true)
    expect(wrapper.text()).toContain('kb')
    await reload()
    expect(note(wrapper, 'collections').exists()).toBe(false)
  })

  it('a late partial answer for another collection sets no note and replaces nothing', async () => {
    let answer!: (value: unknown) => void
    arrange([collections()], { kb: [new Promise((resolve) => { answer = resolve })], other: [documents('doc-other')] })
    const wrapper = await show()
    await open(wrapper, 0)
    await open(wrapper, 1)
    answer(documents('doc-kb', 'store unavailable'))
    await flushPromises()
    expect(wrapper.text()).toContain('doc-other')
    expect(wrapper.text()).not.toContain('doc-kb')
    expect(note(wrapper, 'documents').exists()).toBe(false)
  })

  it('a late partial search does not put its note back on the next collection', async () => {
    let answer!: (value: unknown) => void
    arrange([collections()], { kb: [documents('doc-kb')], other: [documents('doc-other')] })
    apiClient.post.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    const wrapper = await show()
    await open(wrapper, 0)
    await search(wrapper)
    await open(wrapper, 1)
    answer(hits('store unavailable'))
    await flushPromises()
    expect(note(wrapper, 'search').exists()).toBe(false)
    expect(wrapper.find('.search-result-item').exists()).toBe(false)
  })
})
