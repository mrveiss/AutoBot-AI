// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23995: Knowledge Health shows the server's own totals, whether or not the entries were listed before.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, shallowMount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { BaseButton } from '@autobot/ui'

const controller = vi.hoisted(() => ({ refreshStats: vi.fn(), getDetailedStats: vi.fn(), loadAllDocuments: vi.fn() }))
const saveTextFile = vi.hoisted(() => vi.fn())
vi.mock('@/models/controllers/index', () => ({ useKnowledgeController: () => controller }))
vi.mock('vue-router', () => ({ useRoute: () => ({ query: { tab: 'manage' } }) }))
vi.mock('@autobot/ui', async (importOriginal) => ({ ...(await importOriginal<typeof import('@autobot/ui')>()), saveTextFile }))
vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (key: string) => key }),
}))

import KnowledgeEntries from '../KnowledgeEntries.vue'
import KnowledgeEntriesTable from '../KnowledgeEntriesTable.vue'
import KnowledgeHealthAnalytics from '../KnowledgeHealthAnalytics.vue'
import { RecentActivityPanel, StatsActionsPanel, StatsChartsSection, StatsOverviewCards, TagCloudPanel } from '../stats'
import { typeColor, typeLabel } from '@/composables/knowledge/useKnowledgeFigures'
import { useKnowledgeListStatus } from '@/stores/useKnowledgeListStatus'
import { useKnowledgeStore, type KnowledgeDocument } from '@/stores/useKnowledgeStore'

const $t = (key: string) => key
const slots = '<div><slot /><slot name="actions" /></div>'
const global = { mocks: { $t }, renderStubDefaultSlot: true, stubs: { BaseAlert: { template: slots } } }

const NEW = new Date()
const OLD = new Date('2020-01-01T00:00:00Z')
const entry = (id: string, tags: string[], createdAt: Date): KnowledgeDocument => ({
  id, title: id, content: '', source: '', type: 'document', tags, category: 'a', createdAt, updatedAt: createdAt,
})
// Two of the five documents the server counted were listed: the totals must not come from the list.
const ENTRIES = [entry('one', ['constructor', 'net'], NEW), entry('two', ['net'], OLD)]
const DETAIL = {
  status: 'online',
  degraded: false,
  type_breakdown: { document: 3, man_page: 2 },
  size_metrics: { total_content_size: 5000, average_fact_size: 1000 },
}

const listEntries = async () => {
  useKnowledgeStore().setDocuments(ENTRIES)
  useKnowledgeListStatus().loaded(false)
}

async function open() {
  const wrapper = shallowMount(KnowledgeHealthAnalytics, { global })
  await flushPromises()
  return wrapper
}

describe('the figures of Knowledge Health', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    controller.refreshStats.mockResolvedValue(undefined)
    controller.getDetailedStats.mockResolvedValue(DETAIL)
    controller.loadAllDocuments.mockImplementation(listEntries)
  })

  it.each(['directly', 'after the Manage tab'])('are the counts of the server when opened %s', async (opened) => {
    if (opened !== 'directly') await listEntries()
    const wrapper = await open()
    expect(controller.loadAllDocuments).toHaveBeenCalledOnce()
    expect(wrapper.getComponent(StatsOverviewCards).props()).toMatchObject({
      documentCount: 5, totalStorageSize: 5000, avgDocSize: 1000, entries: 'read', uniqueTagsCount: 2, avgTagsPerDoc: '1.5',
    })
    expect(wrapper.getComponent(StatsChartsSection).props()).toMatchObject({
      documentsByType: DETAIL.type_breakdown, totalDocuments: 5,
    })
  })

  it('show that tags and recent activity are loading until the entries have arrived', async () => {
    let arrive: () => void = () => undefined
    controller.loadAllDocuments.mockImplementation(() => new Promise<void>((done) => {
      arrive = () => void listEntries().then(done)
    }))
    const wrapper = await open()
    expect(wrapper.getComponent(StatsOverviewCards).props()).toMatchObject({ documentCount: 5, entries: 'pending' })
    expect(wrapper.get('[role="status"]').text()).toBe('knowledge.entries.loadingEntries')
    for (const panel of [RecentActivityPanel, TagCloudPanel, StatsActionsPanel]) expect(wrapper.findComponent(panel).exists()).toBe(false)

    arrive()
    await flushPromises()
    for (const panel of [RecentActivityPanel, TagCloudPanel, StatsActionsPanel]) expect(wrapper.findComponent(panel).exists()).toBe(true)
  })

  it('say that the entries could not be read, and read them again on Retry', async () => {
    controller.loadAllDocuments.mockImplementationOnce(async () => useKnowledgeListStatus().failed())
    const wrapper = await open()
    expect(wrapper.text()).toContain('knowledge.stats.entriesUnread')
    expect(wrapper.findComponent(TagCloudPanel).exists()).toBe(false)
    wrapper.getComponent(BaseButton).vm.$emit('click')
    await flushPromises()
    expect(wrapper.findComponent(TagCloudPanel).exists()).toBe(true)
  })

  it.each([['entriesStale', false], ['entriesTruncated', true]] as const)('keep the entries that were read, with the note %s', async (note, cut) => {
    controller.loadAllDocuments.mockImplementation(async () => {
      useKnowledgeListStatus().loaded(cut)
      if (!cut) useKnowledgeListStatus().failed()
    })
    const wrapper = await open()
    expect(wrapper.text()).toContain(`knowledge.stats.${note}`)
    expect(wrapper.findComponent(TagCloudPanel).exists()).toBe(true)
  })

  it('show that the entries are loading again after a read that failed earlier', async () => {
    useKnowledgeListStatus().failed()
    useKnowledgeStore().isLoading = true
    controller.loadAllDocuments.mockReturnValue(new Promise(() => undefined))
    const text = (await open()).text()
    expect(text).toContain('knowledge.entries.loadingEntries')
    expect(text).not.toContain('knowledge.stats.entriesUnread')
  })

  it('count a tag named like an inherited member', async () => {
    const tags = (await open()).getComponent(TagCloudPanel).props('tags')
    expect(tags).toEqual([{ name: 'net', count: 2, size: 2 }, { name: 'constructor', count: 1, size: 0.8 }])
  })

  it('are the same in the export and in the report', async () => {
    const category = { id: 'a', description: '', updatedAt: NEW }
    useKnowledgeStore().categories = [{ ...category, name: 'a', documentCount: 5 }, { ...category, name: 'manuals', documentCount: 15 }]
    controller.loadAllDocuments.mockImplementation(async () => {
      await listEntries()
      useKnowledgeListStatus().failed()
    })
    const actions = (await open()).getComponent(StatsActionsPanel)
    actions.vm.$emit('export')
    actions.vm.$emit('generate-report')
    const [exported, report] = saveTextFile.mock.calls.map(([text]) => text as string)
    expect(JSON.parse(exported)).toMatchObject({
      overview: { totalDocuments: 5, uniqueTags: 2, totalStorageSize: 5000, averageDocumentSize: 1000, averageTagsPerDocument: '1.5', averageDocumentsPerCategory: 10 },
      documentTypes: DETAIL.type_breakdown,
      categories: [{ name: 'a', documentCount: 5, percentage: '25.0' }, { name: 'manuals', documentCount: 15, percentage: '75.0' }],
      entriesStale: true,
      entriesTruncated: false,
    })
    const stale = '- Tags and recent documents may be out of date'
    for (const line of ['- Total Documents: 5', '- Unique Tags: 2', '- Document: 3 (60%)', '- Man page: 2 (40%)', stale, '- Documents added this week: 1']) {
      expect(report).toContain(line)
    }
  })
})

describe('the overview cards', () => {
  it.each([['pending', 'common.loading'], ['unread', 'knowledge.stats.unavailable'], ['read', '7']] as const)(
    'show the unique tags while the entries are %s as %s',
    (entries, shown) => {
      const figures = { documentCount: 5, categoryCount: 1, uniqueTagsCount: 7, avgDocsPerCategory: 5, avgTagsPerDoc: '1.0' }
      const wrapper = shallowMount(StatsOverviewCards, { global, props: { ...figures, entries, totalStorageSize: 0, avgDocSize: 0 } })
      expect(wrapper.text()).toContain(shown)
      expect(wrapper.text().includes('7')).toBe(entries === 'read')
      expect(wrapper.text().includes('knowledge.stats.overview.avgTagsPerDoc')).toBe(entries === 'read')
    },
  )
})

describe('the documents by type', () => {
  it.each([['document', 'Document', 'var(--color-info)'], ['man_page', 'Man page', 'var(--text-tertiary)'], ['constructor', 'Constructor', 'var(--text-tertiary)']])(
    'name and colour the type %s',
    (type, label, color) => expect([typeLabel(type), typeColor(type)]).toEqual([label, color]),
  )
})

describe('the Manage list whose first read failed (#23994)', () => {
  it.each([[false, 'knowledge.entries.listUnread'], [true, 'knowledge.entries.listStale']])(
    'after an earlier read: %s, shows %s',
    async (readBefore, notice) => {
      setActivePinia(createPinia())
      if (readBefore) useKnowledgeListStatus().loaded(false)
      controller.loadAllDocuments.mockImplementation(async () => useKnowledgeListStatus().failed())
      const stubs = { ...global.stubs, BaseTabs: { template: '<div><slot name="panel-manage" /></div>' } }
      const wrapper = shallowMount(KnowledgeEntries, { global: { ...global, stubs } })
      await flushPromises()
      expect(wrapper.text()).toContain(notice)
      expect(wrapper.findComponent(KnowledgeEntriesTable).exists()).toBe(readBefore)
    },
  )

  it('reads again on Retry and shows the table while that read runs', async () => {
    setActivePinia(createPinia())
    controller.loadAllDocuments.mockImplementationOnce(async () => useKnowledgeListStatus().failed())
    const stubs = { ...global.stubs, BaseTabs: { template: '<div><slot name="panel-manage" /></div>' } }
    const wrapper = shallowMount(KnowledgeEntries, { global: { ...global, stubs } })
    await flushPromises()
    controller.loadAllDocuments.mockImplementationOnce(async () => {
      useKnowledgeStore().isLoading = true
    })
    wrapper.getComponent(BaseButton).vm.$emit('click')
    await flushPromises()
    expect(controller.loadAllDocuments).toHaveBeenCalledTimes(2)
    expect(wrapper.findComponent(KnowledgeEntriesTable).props('loading')).toBe(true)
  })
})
