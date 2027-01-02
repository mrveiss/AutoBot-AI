// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #23560: an open graph shows a new fact on a knowledge_changed event, patched in, with no redraw. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { ref } from 'vue'
import KnowledgeGraph from '../KnowledgeGraph.vue'
import {
  KNOWLEDGE_MIN_READ_INTERVAL_MS,
  KNOWLEDGE_READ_DELAY_MS,
} from '@/composables/knowledge/useKnowledgeChanges'

const bus = vi.hoisted(() => ({
  events: new Map<string, (event: { event_type: string; payload?: unknown }) => void>(),
  resync: new Map<string, () => void>(),
}))
const api = vi.hoisted(() => ({ get: vi.fn(), call: vi.fn(), post: vi.fn() }))

const extracted = vi.hoisted(() => ({ graph: vi.fn(), relationships: vi.fn(), summaries: vi.fn() }))

vi.mock('@/utils/ApiClient', () => ({ default: api }))
vi.mock('@/composables/knowledge/extractedGraphSource', () => ({
  EXTRACTED_ENTITY_LIMIT: 100,
  readExtractedGraph: extracted.graph,
  readRelationships: extracted.relationships,
  readDocumentSummaries: extracted.summaries,
  readSummaryBranch: vi.fn(),
}))
vi.mock('@/composables/useEventBus', () => ({
  useEventBus: () => ({
    isConnected: ref(false),
    connect: () => Promise.resolve(),
    subscribe: (channel: string, callback: (event: { event_type: string; payload?: unknown }) => void) => {
      bus.events.set(channel, callback)
      return () => bus.events.delete(channel)
    },
  }),
}))
vi.mock('@/services/LiveEventService', () => ({
  default: {
    onResync: (channel: string, callback: () => void) => {
      bus.resync.set(channel, callback)
      return () => bus.resync.delete(channel)
    },
  },
}))

/** Enough of a Cytoscape core to see what is added, changed, removed and redrawn. */
const canvas = vi.hoisted(() => {
  const held = new Map<string, Record<string, unknown>>()
  const spies = { layout: vi.fn(), fit: vi.fn(), removedAll: vi.fn() }
  const element = (id: string) => ({
    length: held.has(id) ? 1 : 0,
    id: () => id,
    data: (patch: Record<string, unknown>) => Object.assign(held.get(id) as object, patch),
    remove: () => held.delete(id),
    position: () => ({ x: 0, y: 0 }),
  })
  const add = (one: { data: { id: string } }) => held.set(one.data.id, { ...one.data })
  const cy = {
    on: vi.fn(),
    batch: (work: () => void) => work(),
    add: (next: { data: { id: string } } | Array<{ data: { id: string } }>) => [next].flat().forEach(add),
    elements: () => ({
      remove: () => {
        spies.removedAll()
        held.clear()
      },
      forEach: (visit: (one: ReturnType<typeof element>) => void) => [...held.keys()].map(element).forEach(visit),
    }),
    getElementById: element,
    extent: () => ({ x1: 0, x2: 100, y1: 0, y2: 100 }),
    layout: () => {
      spies.layout()
      return { run: vi.fn() }
    },
    fit: spies.fit,
    animate: vi.fn(),
    destroy: vi.fn(),
  }
  return { held, spies, cy }
})

vi.mock('@/composables/charts/useCytoscapeLibrary', () => ({
  useCytoscapeLibrary: (onReady: () => void) => ({
    loading: ref(false),
    error: ref(null),
    cytoscapeModule: ref(() => canvas.cy),
    ensureReady: async () => onReady(),
    retry: vi.fn(),
  }),
}))
vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (key: string) => key, locale: ref('en') }),
}))

const fact = (id: string) => ({ id, name: id, type: 'fact', observations: [id] })
let facts: Array<ReturnType<typeof fact>> = []
/** What a read by id finds; the first page is `facts`. */
let readable = new Map<string, ReturnType<typeof fact>>()
let links: Array<{ from: string; to: string; type: string }> = []
let memory: Array<{ id: string; name: string; type: string; observations: string[] }> = []
let wrapper: VueWrapper

const announce = (...ids: string[]) =>
  bus.events.get('knowledge:changes')?.({
    event_type: 'knowledge_changed',
    payload: { changes: ids.map((id) => ({ kind: 'fact', id, change: 'added' })) },
  })

const pass = async (milliseconds: number) => {
  await vi.advanceTimersByTimeAsync(milliseconds)
  await flushPromises()
}

const knowledgeChanged = async (...ids: string[]) => {
  announce(...ids)
  await pass(KNOWLEDGE_READ_DELAY_MS)
}

const setHidden = (hidden: boolean) => {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
  document.dispatchEvent(new Event('visibilitychange'))
}

const held = () => [...canvas.held.keys()].sort()
const graphReads = () => api.get.mock.calls.filter(([url]) => String(url).includes('multi-source')).length

describe('KnowledgeGraph follows knowledge changes', () => {
  beforeEach(async () => {
    vi.useFakeTimers()
    canvas.held.clear()
    facts = [fact('kept'), fact('gone')]
    readable = new Map()
    links = []
    memory = []
    extracted.graph.mockResolvedValue({ entities: [], relations: [], relationsFailed: 0, more: false })
    extracted.relationships.mockResolvedValue([])
    extracted.summaries.mockResolvedValue([])
    api.get.mockImplementation(async (url: string) => {
      if (url.includes('multi-source')) return { data: { entities: facts, relations: links } }
      if (url.includes('/relations')) return { data: { relations: [{ from: 'm1', to: 'kept', type: 'related_to' }] } }
      return { entities: memory }
    })
    // Only the request by id is a typed `post`; no later page is asked for here.
    api.call.mockImplementation(async (method: string, _address: string, init: { body: { fact_ids: string[] } }) =>
      method === 'post'
        ? { data: { entities: init.body.fact_ids.flatMap((id) => readable.get(id) ?? []), relations: [] } }
        : undefined,
    )
    wrapper = mount(KnowledgeGraph, {
      global: {
        mocks: { $t: (key: string) => key },
        stubs: { Icon: true, MemoryOrphanManager: true, KnowledgeGraphMoreFacts: true },
      },
    })
    await flushPromises()
    vi.clearAllMocks()
  })

  afterEach(() => {
    setHidden(false)
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('adds the new fact and removes the deleted one without redrawing', async () => {
    facts = [fact('kept'), fact('from-extraction')]

    await knowledgeChanged('from-extraction')

    expect(held()).toEqual(['from-extraction', 'kept'])
    expect(canvas.spies.removedAll).not.toHaveBeenCalled()
    expect(canvas.spies.layout).not.toHaveBeenCalled()
    expect(canvas.spies.fit).not.toHaveBeenCalled()
  })

  it('adds a named fact the shown page does not hold, and keeps one the page no longer holds', async () => {
    readable.set('far-down', fact('far-down'))
    readable.set('gone', fact('gone'))
    facts = [fact('kept')]

    await knowledgeChanged('far-down')

    expect(held()).toEqual(['far-down', 'gone', 'kept'])
  })

  it('reads the graph again when the server says events may be lost', async () => {
    facts = [...facts, fact('missed')]

    bus.resync.get('knowledge:changes')?.()
    await pass(KNOWLEDGE_READ_DELAY_MS)

    expect(canvas.held.has('missed')).toBe(true)
  })

  it('keeps what is shown when the changed graph cannot be read', async () => {
    api.get.mockRejectedValue(new Error('down'))

    await knowledgeChanged()

    expect(held()).toEqual(['gone', 'kept'])
  })

  it('keeps what is shown when a relation read fails', async () => {
    memory = [{ id: 'm1', name: 'm1', type: 'task', observations: [] }]
    await knowledgeChanged()
    const before = held()
    api.get.mockImplementation(async (url: string) => {
      if (url.includes('/relations')) throw new Error('down')
      return url.includes('multi-source') ? { data: { entities: [], relations: [] } } : { entities: memory }
    })

    await pass(KNOWLEDGE_MIN_READ_INTERVAL_MS)
    await knowledgeChanged()

    expect(before.some((id) => id.includes('related_to'))).toBe(true)
    expect(held()).toEqual(before)
  })

  it('keeps a fact link the answer lacks until an event names it removed', async () => {
    const link = JSON.stringify(['kept', 'gone', 'related_to'])
    links = [{ from: 'kept', to: 'gone', type: 'related_to' }]
    await knowledgeChanged()
    links = []

    await pass(KNOWLEDGE_MIN_READ_INTERVAL_MS)
    await knowledgeChanged()
    expect(canvas.held.has(link)).toBe(true)

    await pass(KNOWLEDGE_MIN_READ_INTERVAL_MS)
    bus.events.get('knowledge:changes')?.({
      event_type: 'knowledge_changed',
      payload: { changes: [{ kind: 'relation', id: 'kept|related_to|gone', change: 'removed' }] },
    })
    await pass(KNOWLEDGE_READ_DELAY_MS)
    expect(held()).toEqual(['gone', 'kept'])
  })

  it('draws what an extraction stored once the event arrives, and says when more exist', async () => {
    const found = { id: 'e1', name: 'e1', type: 'concept', observations: [], metadata: { extracted: true } }
    extracted.graph.mockResolvedValue({ entities: [found], relations: [], relationsFailed: 0, more: true })

    await knowledgeChanged()

    expect(canvas.held.has('e1')).toBe(true)
    expect(wrapper.text()).toContain('knowledge.graph.moreExtracted')
  })

  it('selects a node from the list and reads its relationships', async () => {
    const found = { id: 'e1', name: 'e1', type: 'concept', observations: [], metadata: { extracted: true } }
    extracted.graph.mockResolvedValue({ entities: [found], relations: [], relationsFailed: 0, more: false })
    await knowledgeChanged()

    await wrapper.find('#entity-pick').setValue('e1')
    await flushPromises()

    expect(extracted.relationships).toHaveBeenCalledWith('e1')
    expect(wrapper.text()).toContain('knowledge.graph.panel.noRelations')
  })

  it('starts two reads at least the minimum interval apart', async () => {
    await knowledgeChanged()
    await knowledgeChanged()
    expect(graphReads()).toBe(1)

    await pass(KNOWLEDGE_MIN_READ_INTERVAL_MS)

    expect(graphReads()).toBe(2)
  })

  it('reads once when a hidden tab is shown again', async () => {
    setHidden(true)
    await knowledgeChanged()
    await knowledgeChanged()
    await pass(KNOWLEDGE_MIN_READ_INTERVAL_MS)
    expect(graphReads()).toBe(0)

    setHidden(false)
    await pass(KNOWLEDGE_READ_DELAY_MS)

    expect(graphReads()).toBe(1)
  })

  it('starts no read after it is closed', async () => {
    announce()
    wrapper.unmount()

    await pass(KNOWLEDGE_MIN_READ_INTERVAL_MS)

    expect(graphReads()).toBe(0)
  })
})
