// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24012: the choices of the upload form reach the request, and the answer reaches the form.
import { expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const repository = vi.hoisted(() => ({ addTextToKnowledge: vi.fn(), getAllEntries: vi.fn(), getCategories: vi.fn() }))
vi.mock('@/models/repositories/KnowledgeRepository', () => ({ knowledgeRepository: repository }))
vi.mock('@/utils/ApiClient', () => ({ default: { get: vi.fn() } }))

import { KnowledgeController } from '../KnowledgeController'

it('hands both access choices on, and gives back what the server said', async () => {
  setActivePinia(createPinia())
  const answer = { success: true, document_id: 'f1', status: 'duplicate' }
  repository.addTextToKnowledge.mockResolvedValue(answer)
  repository.getAllEntries.mockResolvedValue({ success: true, entries: [], truncated: false })
  repository.getCategories.mockResolvedValue({ rows: [], degraded: false })

  const access = { access_level: 'general', visibility: 'system' }
  expect(await new KnowledgeController().addTextDocument('C', 'T', 'K', ['x'], access)).toEqual(answer)
  expect(repository.addTextToKnowledge).toHaveBeenCalledWith({ content: 'C', title: 'T', category: 'K', tags: ['x'], ...access })
})
