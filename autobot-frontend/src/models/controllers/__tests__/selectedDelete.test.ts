// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #21989: selected-delete proposal: the selection cap, the empty path, the proposal call and the failure message.
import { describe, it, expect, beforeEach, vi } from 'vitest'

const { bulkDeleteDocuments, watchApprovedDelete } = vi.hoisted(() => ({
  bulkDeleteDocuments: vi.fn(),
  watchApprovedDelete: vi.fn(),
}))

vi.mock('@/i18n', () => ({
  default: {
    global: {
      t: (key: string, params?: Record<string, unknown>) =>
        params ? `${key}|${JSON.stringify(params)}` : key,
    },
  },
}))
vi.mock('@/models/repositories/KnowledgeRepository', () => ({
  knowledgeRepository: { bulkDeleteDocuments },
}))
vi.mock('../approvedDeleteWatch', () => ({ watchApprovedDelete }))

import {
  MAX_SELECTED_DELETE,
  proposeSelectedDelete,
  type SelectedDeleteHooks,
} from '../selectedDelete'

function makeHooks(): SelectedDeleteHooks {
  return {
    notify: vi.fn(),
    fail: vi.fn(),
    dropRows: vi.fn(),
    resync: vi.fn().mockResolvedValue(undefined),
  }
}

describe('proposeSelectedDelete (#21989)', () => {
  beforeEach(() => {
    bulkDeleteDocuments.mockReset()
    watchApprovedDelete.mockReset()
  })

  it('an empty selection notifies deleteNothingSelected and sends no request', async () => {
    const hooks = makeHooks()
    await proposeSelectedDelete([], hooks)
    expect(hooks.notify).toHaveBeenCalledWith('knowledge.entries.deleteNothingSelected')
    expect(bulkDeleteDocuments).not.toHaveBeenCalled()
    expect(watchApprovedDelete).not.toHaveBeenCalled()
  })

  it('a selection over MAX_SELECTED_DELETE notifies deleteTooMany and sends no request', async () => {
    const hooks = makeHooks()
    const ids = Array.from({ length: MAX_SELECTED_DELETE + 1 }, (_, i) => `d${i}`)
    await proposeSelectedDelete(ids, hooks)
    expect(hooks.notify).toHaveBeenCalledWith(
      `knowledge.entries.deleteTooMany|${JSON.stringify({ max: MAX_SELECTED_DELETE })}`,
    )
    expect(bulkDeleteDocuments).not.toHaveBeenCalled()
  })

  it('a selection of exactly MAX_SELECTED_DELETE is proposed', async () => {
    bulkDeleteDocuments.mockResolvedValue({ approval_id: 'a1' })
    const ids = Array.from({ length: MAX_SELECTED_DELETE }, (_, i) => `d${i}`)
    await proposeSelectedDelete(ids, makeHooks())
    expect(bulkDeleteDocuments).toHaveBeenCalledWith(ids)
  })

  it('a successful proposal watches the approval and notifies deleteProposed', async () => {
    bulkDeleteDocuments.mockResolvedValue({ approval_id: 'a1' })
    const hooks = makeHooks()
    await proposeSelectedDelete(['d1', 'd2'], hooks)
    expect(bulkDeleteDocuments).toHaveBeenCalledWith(['d1', 'd2'])
    expect(hooks.notify).toHaveBeenCalledWith('knowledge.entries.deleteProposed')
    expect(hooks.fail).not.toHaveBeenCalled()
    const [approvalId, onDone, onNotDone] = watchApprovedDelete.mock.calls[0]
    expect(approvalId).toBe('a1')
    expect(hooks.dropRows).not.toHaveBeenCalled()
    onDone()
    expect(hooks.dropRows).toHaveBeenCalledWith(['d1', 'd2'])
    onNotDone()
    expect(hooks.dropRows).toHaveBeenCalledTimes(1)
  })

  it('done drops the rows, then queues one resync so an in-flight read cannot bring them back', async () => {
    bulkDeleteDocuments.mockResolvedValue({ approval_id: 'a1' })
    const hooks = makeHooks()
    const order: string[] = []
    ;(hooks.dropRows as ReturnType<typeof vi.fn>).mockImplementation(() => order.push('drop'))
    ;(hooks.resync as ReturnType<typeof vi.fn>).mockImplementation(async () => { order.push('resync') })
    await proposeSelectedDelete(['d1'], hooks)
    const [, onDone, onNotDone] = watchApprovedDelete.mock.calls[0]
    onDone()
    expect(order).toEqual(['drop', 'resync'])
    onNotDone()
    expect(order).toEqual(['drop', 'resync', 'resync'])
  })

  it('a request failure reports deleteProposeFailed with the message and rethrows', async () => {
    bulkDeleteDocuments.mockRejectedValue(new Error('boom'))
    const hooks = makeHooks()
    await expect(proposeSelectedDelete(['d1'], hooks)).rejects.toThrow('boom')
    expect(hooks.fail).toHaveBeenCalledWith(
      `knowledge.entries.deleteProposeFailed|${JSON.stringify({ message: 'boom' })}`,
    )
    expect(watchApprovedDelete).not.toHaveBeenCalled()
    expect(hooks.notify).not.toHaveBeenCalled()
  })

  it('a non-Error failure falls back to deleteUnknownError', async () => {
    bulkDeleteDocuments.mockRejectedValue('nope')
    const hooks = makeHooks()
    await expect(proposeSelectedDelete(['d1'], hooks)).rejects.toBe('nope')
    expect(hooks.fail).toHaveBeenCalledWith(
      `knowledge.entries.deleteProposeFailed|${JSON.stringify({ message: 'knowledge.entries.deleteUnknownError' })}`,
    )
  })
})
