// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #22356: figures that could not be read are replaced by a notice, never shown as 0.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, shallowMount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { BaseAlert, BaseButton } from '@autobot/ui'

const controller = vi.hoisted(() => ({ refreshStats: vi.fn(), getDetailedStats: vi.fn(), loadAllDocuments: vi.fn() }))
vi.mock('@/models/controllers/index', () => ({ useKnowledgeController: () => controller }))
vi.mock('vue-router', () => ({ useRoute: () => ({ query: { tab: 'manage' } }) }))
vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (key: string) => key }),
}))
const facts = vi.hoisted(() => ({ refreshCategoryFacts: vi.fn() }))
vi.mock('@/composables/knowledge/useKnowledgeStats', async () => {
  const { ref } = await import('vue')
  return { useKnowledgeStats: () => ({ categoryFactCounts: ref({}), ...facts }) }
})
vi.mock('@/composables/knowledge/useVectorStats', async () => {
  const { ref } = await import('vue')
  return { useVectorStats: () => ({ vectorStats: ref({ total_facts: 5, categories: ['a'] }) }) }
})

import KnowledgeEntries from '../KnowledgeEntries.vue'
import KnowledgeHealthAnalytics from '../KnowledgeHealthAnalytics.vue'
import KnowledgeUpload from '../KnowledgeUpload.vue'
import VectorStatsSection from '../stats/VectorStatsSection.vue'
import { StatsActionsPanel, StatsChartsSection, StatsOverviewCards } from '../stats'
import { useKnowledgeListStatus } from '@/stores/useKnowledgeListStatus'

const global = { mocks: { $t: (key: string) => key }, renderStubDefaultSlot: true }
const FIGURES = [VectorStatsSection, StatsOverviewCards, StatsChartsSection, StatsActionsPanel]

async function shown() {
  const wrapper = shallowMount(KnowledgeHealthAnalytics, { global })
  await flushPromises()
  return {
    notice: wrapper.findComponent(BaseAlert).exists(),
    figures: FIGURES.filter((figure) => wrapper.findComponent(figure).exists()).length,
  }
}

describe('knowledge figures that could not be read', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    controller.refreshStats.mockResolvedValue(undefined)
    controller.getDetailedStats.mockResolvedValue({ status: 'online', degraded: false })
    controller.loadAllDocuments.mockImplementation(async () => useKnowledgeListStatus().loaded(false))
  })

  it('shows the figures and no notice when everything was read', async () => {
    expect(await shown()).toEqual({ notice: false, figures: FIGURES.length })
  })

  it.each([{ status: 'online', degraded: true }, { status: 'offline', degraded: false }, {}, null, undefined])(
    'shows the notice instead of the figures for the answer %j',
    async (answer) => {
      controller.getDetailedStats.mockResolvedValue(answer)
      expect(await shown()).toEqual({ notice: true, figures: 0 })
    },
  )

  it.each(['refreshStats', 'getDetailedStats'] as const)('shows neither while %s is pending', async (read) => {
    controller[read].mockReturnValue(new Promise(() => undefined))
    expect(await shown()).toEqual({ notice: false, figures: 0 })
  })

  it('draws no bars while the counts of the distribution are pending', async () => {
    facts.refreshCategoryFacts.mockReturnValue(new Promise(() => undefined))
    const wrapper = shallowMount(VectorStatsSection, { global })
    await flushPromises()
    expect(wrapper.find('.category-bar').exists()).toBe(false)
    expect(wrapper.get('[role="status"]').text()).toBe('common.loading')
  })

  it('reads again on Retry and then shows the figures', async () => {
    controller.getDetailedStats.mockResolvedValueOnce({ status: 'online', degraded: true })
    const stubs = { BaseAlert: { template: '<div><slot /><slot name="actions" /></div>' } }
    const wrapper = shallowMount(KnowledgeHealthAnalytics, { global: { ...global, stubs } })
    await flushPromises()
    wrapper.getComponent(BaseButton).vm.$emit('click')
    await flushPromises()
    expect(controller.refreshStats).toHaveBeenCalledTimes(2)
    expect(wrapper.findComponent(StatsOverviewCards).exists()).toBe(true)
  })

  it('shows the notice when the read fails', async () => {
    controller.getDetailedStats.mockRejectedValue(new Error('down'))
    expect(await shown()).toEqual({ notice: true, figures: 0 })
  })

  it('shows the notice when only the categories were degraded', async () => {
    useKnowledgeListStatus().categoriesRead(true)
    expect(await shown()).toEqual({ notice: true, figures: 0 })
  })

  it.each([[null, true], [{ a: 5 }, false]])('the distribution for the counts %j: notice %s', async (counts, notice) => {
    facts.refreshCategoryFacts.mockResolvedValue(counts)
    const wrapper = shallowMount(VectorStatsSection, { global })
    await flushPromises()
    expect(wrapper.findComponent(BaseAlert).exists()).toBe(notice)
    expect(wrapper.find('.category-bar').exists()).toBe(!notice)
  })

  it.each([true, false])('the upload and manage tabs say that the categories are degraded: %s', (degraded) => {
    useKnowledgeListStatus().categoriesRead(degraded)
    const stubs = { BaseTabs: { template: '<div><slot name="panel-manage" /></div>' } }
    for (const screen of [KnowledgeUpload, KnowledgeEntries]) {
      const wrapper = shallowMount(screen, { global: { ...global, stubs } })
      expect(wrapper.text().includes('knowledge.entries.categoriesDegraded')).toBe(degraded)
    }
  })
})
