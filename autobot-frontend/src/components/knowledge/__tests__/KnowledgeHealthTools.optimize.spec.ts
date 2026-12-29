// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #21383: "Optimize" asks for approval to clean up (with the body the route needs), says so, then reindexes.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { knowledgeRepository } from '@/models/repositories/KnowledgeRepository'
import { useAppStore } from '@/stores/useAppStore'
import KnowledgeHealthTools from '../KnowledgeHealthTools.vue'

const { mockCall } = vi.hoisted(() => ({ mockCall: vi.fn() }))

vi.mock('@/utils/ApiClient', () => ({ default: { call: mockCall, get: vi.fn(), post: vi.fn() } }))
// The real controller, without the sibling controllers the index also builds.
vi.mock('@/models/controllers/index', async () => {
  const { KnowledgeController } = await import('@/models/controllers/KnowledgeController')
  const controller = new KnowledgeController()
  controller.refreshStats = () => Promise.resolve()
  return { useKnowledgeController: () => controller }
})
vi.mock('@/composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({ confirm: () => Promise.resolve(true) }),
}))
vi.mock('@/stores/useLlcCompanyStore', () => ({ useLlcCompanyStore: () => ({ selectedCompanyId: '' }) }))
// The other tools on the tab load their own data and are not under test.
vi.mock('@/components/knowledge/DeduplicationManager.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/components/knowledge/SessionOrphanManager.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/components/knowledge/CleanupStatistics.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/components/knowledge/BackupManager.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/components/knowledge/SystemKnowledgeManager.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/components/knowledge/EmbeddingSwitchManager.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/components/knowledge/OrgModelConfigPanel.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/components/knowledge/FailedVectorizationsManager.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/components/manpage/ManPageManager.vue', () => ({ default: { template: '<div />' } }))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

async function optimize() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const wrapper = mount(KnowledgeHealthTools, {
    global: {
      plugins: [pinia, i18n],
      stubs: { RouterLink: { props: ['to'], template: '<a :data-to="to.name"><slot /></a>' } },
    },
  })
  const button = wrapper.findAll('button').find((b) => b.text().includes(en.knowledge.stats.optimizeDb))!
  await button.trigger('click')
  await flushPromises()
  return wrapper
}

describe('KnowledgeHealthTools: Optimize', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.spyOn(knowledgeRepository, 'reindexKnowledgeBase').mockResolvedValue(undefined as never)
  })

  it('sends the clean-up request with its body, shows the notice and reindexes', async () => {
    mockCall.mockResolvedValue({ status: 'pending_approval', approval_id: 'a-1', proposed_count: 3 })
    const wrapper = await optimize()

    expect(mockCall).toHaveBeenCalledWith('post', '/api/knowledge-maintenance/cleanup', {
      body: { remove_empty: true, remove_orphaned_tags: true, fix_metadata: true, dry_run: false },
    })
    const notice = wrapper.find('[data-testid="maintenance-proposal"]')
    expect(notice.text()).toContain('Sent for approval. Entries proposed: 3')
    expect(notice.find('a').attributes('data-to')).toBe('approvals')
    expect(knowledgeRepository.reindexKnowledgeBase).toHaveBeenCalled()
  })

  it('keeps an error an error: no notice, no reindex, and it is reported', async () => {
    mockCall.mockResolvedValue({ status: 'error', message: 'Cleanup operation failed' })
    const wrapper = await optimize()

    expect(wrapper.find('[data-testid="maintenance-proposal"]').exists()).toBe(false)
    expect(knowledgeRepository.reindexKnowledgeBase).not.toHaveBeenCalled()
    expect(JSON.stringify(useAppStore().systemNotifications)).toContain('Cleanup operation failed')
  })
})
