// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #22501: the category read is secondary. It never holds the entries table or an edit, and a failure is recorded.
// #22356: a degraded answer keeps the counts already shown.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const repository = vi.hoisted(() => ({
  getAllEntries: vi.fn(),
  getCategories: vi.fn(),
  updateDocument: vi.fn(),
  deleteDocument: vi.fn(),
}))
vi.mock('@/models/repositories/KnowledgeRepository', () => ({ knowledgeRepository: repository }))
const proposal = vi.hoisted(() => ({ resync: undefined as undefined | (() => Promise<void>) }))
vi.mock('../selectedDelete', () => ({
  proposeSelectedDelete: async (_ids: string[], hooks: { resync: () => Promise<void> }) => {
    proposal.resync = hooks.resync
  },
}))
const get = vi.hoisted(() => vi.fn())
vi.mock('@/utils/ApiClient', () => ({ default: { get } }))

import { KnowledgeController } from '../KnowledgeController'
import { useKnowledgeListStatus } from '@/stores/useKnowledgeListStatus'
import { useKnowledgeStore } from '@/stores/useKnowledgeStore'

const never = new Promise<never>(() => undefined)
const entry = { id: 'e1', title: 'T', content: 'c', source: 's', category: 'a', type: 'document' }
const answer = (count: number, degraded = false) => ({ rows: [{ id: 'a', name: 'a', count }], degraded })

describe('the category read of the knowledge screens', () => {
  let controller: KnowledgeController

  beforeEach(() => {
    setActivePinia(createPinia())
    repository.getAllEntries.mockResolvedValue({ success: true, entries: [entry], truncated: false })
    repository.updateDocument.mockResolvedValue({})
    repository.deleteDocument.mockResolvedValue(undefined)
    controller = new KnowledgeController()
  })

  it('leaves the entries loaded and not loading while it is pending', async () => {
    repository.getCategories.mockReturnValue(never)
    await controller.loadAllDocuments()
    expect(repository.getCategories).toHaveBeenCalledOnce()
    expect(useKnowledgeStore().documents.map((d) => d.id)).toEqual(['e1'])
    expect(useKnowledgeStore().isLoading).toBe(false)
  })

  it('does not hold an edit, a delete or the re-read after an approved delete', async () => {
    repository.getCategories.mockReturnValue(never)
    await controller.updateDocument('e1', { category: 'b' })
    await controller.deleteDocument('e1')
    await controller.bulkUpdateCategory(['e1'], 'b')
    await controller.bulkDeleteDocuments(['e1'])
    await proposal.resync!()
    expect(repository.getAllEntries).toHaveBeenCalledOnce()
  })

  it('records a failure, keeps the list, and clears the record when a later read succeeds', async () => {
    const [store, status] = [useKnowledgeStore(), useKnowledgeListStatus()]
    repository.getCategories.mockResolvedValueOnce(answer(3))
    await controller.refreshStats()
    expect([store.categories[0].documentCount, status.categoriesDegraded]).toEqual([3, false])

    repository.getCategories.mockRejectedValueOnce(new Error('down'))
    await controller.refreshStats()
    expect([store.categories.length, status.categoriesDegraded]).toEqual([1, true])

    repository.getCategories.mockResolvedValueOnce(answer(4))
    await controller.refreshStats()
    expect([store.categories[0].documentCount, status.categoriesDegraded]).toEqual([4, false])
  })

  it('keeps the shown counts on a degraded answer, and the shown list on an empty one', async () => {
    const [store, status] = [useKnowledgeStore(), useKnowledgeListStatus()]
    repository.getCategories.mockResolvedValueOnce(answer(3))
    await controller.loadCategories()
    for (const reply of [answer(0, true), { rows: [], degraded: true }]) {
      repository.getCategories.mockResolvedValueOnce(reply)
      await controller.loadCategories()
      expect([store.categories.map((c) => c.documentCount), status.categoriesDegraded]).toEqual([[3], true])
    }
  })

  it('ignores an answer older than one already shown', async () => {
    let finishFirst!: (reply: ReturnType<typeof answer>) => void
    repository.getCategories.mockReturnValueOnce(new Promise((resolve) => (finishFirst = resolve)))
    const first = controller.loadCategories()
    repository.getCategories.mockResolvedValueOnce(answer(7))
    await controller.loadCategories()
    finishFirst(answer(1, true))
    await first
    expect(useKnowledgeStore().categories[0].documentCount).toBe(7)
    expect(useKnowledgeListStatus().categoriesDegraded).toBe(false)
  })

  it('settles an overtaken read only when the later one is shown', async () => {
    let finishSecond!: (reply: ReturnType<typeof answer>) => void
    repository.getCategories.mockResolvedValueOnce(answer(1))
    repository.getCategories.mockReturnValueOnce(new Promise((resolve) => (finishSecond = resolve)))
    let settled = false
    const first = controller.loadCategories().then(() => (settled = true))
    void controller.loadCategories()
    await flushPromises()
    expect(settled).toBe(false)
    finishSecond(answer(7))
    await first
    expect(useKnowledgeStore().categories[0].documentCount).toBe(7)
  })

  it('keeps the counts of the server when the entries arrive', async () => {
    repository.getCategories.mockResolvedValueOnce(answer(9))
    await controller.loadCategories()
    repository.getCategories.mockReturnValue(never)
    await controller.loadAllDocuments()
    expect(useKnowledgeStore().categories[0].documentCount).toBe(9)
    useKnowledgeStore().deleteDocument('e1')
    expect(useKnowledgeStore().categories[0].documentCount).toBe(8)
    useKnowledgeStore().categories[0].documentCount = 0
    await controller.loadAllDocuments()
    useKnowledgeStore().deleteDocument('e1')
    expect(useKnowledgeStore().categories[0].documentCount).toBe(0)
  })

  it('takes the counts after an approved delete from the server, also when the entries cannot be read', async () => {
    await controller.loadAllDocuments()
    repository.getCategories.mockResolvedValueOnce(answer(9)) // read after the delete ran, before its event came
    await controller.loadCategories()
    useKnowledgeStore().bulkDeleteDocuments(['e1', 'not-listed'])
    expect(useKnowledgeStore().documents).toEqual([])
    expect(useKnowledgeStore().categories[0].documentCount).toBe(9)

    repository.getAllEntries.mockRejectedValueOnce(new Error('down'))
    repository.getCategories.mockResolvedValueOnce(answer(7))
    await controller.loadAllDocuments()
    await flushPromises()
    expect(useKnowledgeStore().categories[0].documentCount).toBe(7)
  })

  it('a pending /stats read does not put the entries table into its loading state', async () => {
    get.mockReturnValue(never)
    void useKnowledgeStore().refreshStats()
    await flushPromises()
    expect(get).toHaveBeenCalledOnce()
    expect(useKnowledgeStore().isLoading).toBe(false)
  })
})
