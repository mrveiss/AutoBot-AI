// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// useChatSidebarSessions (#18243): search, multi-select, rename, share and delete, as they behaved
// inside ChatSidebar before the extraction.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { reactive } from 'vue'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'

const h = vi.hoisted(() => ({
  store: {
    sessions: [] as unknown[],
    currentSessionId: 'a' as string | null,
    activeChatContext: {} as Record<string, unknown>,
  },
  controller: {
    deleteChatSession: vi.fn().mockResolvedValue(undefined),
    updateSessionTitle: vi.fn(),
    getSessionFacts: vi.fn().mockResolvedValue({ facts: [{ id: 'f1' }, { id: 'f2' }] }),
    preserveSessionFacts: vi.fn().mockResolvedValue({ updated_count: 1 }),
  },
  confirm: vi.fn().mockResolvedValue(true),
  showToast: vi.fn(),
  call: vi.fn().mockResolvedValue({ files: [] }),
}))
vi.mock('@/stores/useChatStore', () => ({ useChatStore: () => h.store }))
vi.mock('@/models/controllers', () => ({ useChatController: () => h.controller }))
vi.mock('@/composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({ confirm: h.confirm }),
}))
vi.mock('@/composables/useNotificationBus', () => ({
  useNotificationBus: () => ({ showToast: h.showToast }),
}))
vi.mock('@/utils/ApiClient', () => ({ default: { call: h.call } }))
vi.mock('@/utils/conversationFileList', () => ({ mapFileList: () => ({ stats: { total: 0 } }) }))

import { useChatSidebarSessions } from '../useChatSidebarSessions'

const session = (id: string, title: string, content?: string) => ({
  id,
  title,
  updatedAt: new Date(),
  messages: content ? [{ sender: 'user', content }] : [],
})

function setup() {
  let api!: ReturnType<typeof useChatSidebarSessions>
  mount(
    {
      setup() {
        api = useChatSidebarSessions()
        return () => null
      },
    },
    {
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
    },
  )
  return api
}

beforeEach(() => {
  vi.clearAllMocks()
  // vitest.config mockReset wipes the defaults set in vi.hoisted, so every test re-applies them (#3070).
  h.confirm.mockResolvedValue(true)
  h.call.mockResolvedValue({ files: [] })
  h.controller.deleteChatSession.mockResolvedValue(undefined)
  h.controller.getSessionFacts.mockResolvedValue({ facts: [{ id: 'f1' }, { id: 'f2' }] })
  h.controller.preserveSessionFacts.mockResolvedValue({ updated_count: 1 })
  h.store.activeChatContext = {}
  h.store.sessions = reactive([
    session('abcdefgh12345678', 'Alpha'),
    session('b', '', 'Hello there, this is a long first message'),
    session('c', ''),
  ])
})

describe('preview and search', () => {
  it('falls back from title to the first user message to a short id', () => {
    const api = setup()
    const [a, b, c] = h.store.sessions as ReturnType<typeof session>[]
    expect(api.getSessionPreview(a as never)).toBe('Chat 12345678...')
    expect(api.getSessionPreview(b as never)).toBe('Hello there, this is a long fi...')
    expect(api.getSessionPreview(c as never)).toBe('Chat c...')
  })

  it('filters by title or preview, case-insensitively, and clears', () => {
    const api = setup()
    api.searchQuery.value = 'ALP'
    expect(api.filteredSessions.value).toHaveLength(1)
    api.searchQuery.value = 'hello'
    expect(api.filteredSessions.value.map((s) => s.id)).toEqual(['b'])
    api.clearSearch()
    expect(api.filteredSessions.value).toHaveLength(3)
  })
})

describe('selection', () => {
  it('enters and leaves selection mode, clearing the selection', () => {
    const api = setup()
    api.enableSelectionMode()
    api.sessionSelection.toggle(h.store.sessions[0] as never)
    expect(api.sessionSelection.selectedCount.value).toBe(1)
    api.cancelSelection()
    expect(api.selectionMode.value).toBe(false)
    expect(api.sessionSelection.selectedCount.value).toBe(0)
  })

  it('deletes every selected session after confirming, and does nothing when declined', async () => {
    const api = setup()
    api.enableSelectionMode()
    api.sessionSelection.toggle(h.store.sessions[0] as never)
    api.sessionSelection.toggle(h.store.sessions[1] as never)
    h.confirm.mockResolvedValueOnce(false)
    await api.deleteSelectedSessions()
    expect(h.controller.deleteChatSession).not.toHaveBeenCalled()
    await api.deleteSelectedSessions()
    expect(h.controller.deleteChatSession).toHaveBeenCalledTimes(2)
    expect(api.selectionMode.value).toBe(false)
  })
})

describe('rename and share', () => {
  it('opens the modal with the title and saves the new name', async () => {
    const api = setup()
    await api.editSessionName(h.store.sessions[0] as never)
    expect(api.showEditModal.value).toBe(true)
    expect(api.editingName.value).toBe('Alpha')
    api.editingName.value = 'Renamed'
    api.saveSessionName()
    expect(h.controller.updateSessionTitle).toHaveBeenCalledWith('abcdefgh12345678', 'Renamed')
    expect(api.showEditModal.value).toBe(false)
  })

  it('opens the share dialog for a session and toasts the result', () => {
    const api = setup()
    api.openShareDialog('b')
    expect(api.showShareDialog.value).toBe(true)
    expect(api.shareTargetSessionId.value).toBe('b')
    api.handleShareComplete({ shared_with: ['x'] })
    expect(api.showShareDialog.value).toBe(false)
    expect(h.showToast).toHaveBeenCalledWith(
      en.chat.sidebar.sharedSuccess.replace('{count}', '1'),
      'success',
    )
  })
})

describe('delete with the knowledge-fact preview', () => {
  it.each([
    [[], [], 0, 'Deleted 1 chat'],
    [
      [{ id: 'f1' }, { id: 'f2' }],
      ['f1', 'f2'],
      2,
      'Deleted 1 chat (facts preserved in knowledge base)',
    ],
    [[{ id: 'f1' }, { id: 'f2' }], [], 0, 'Deleted 1 chat and removed associated facts'],
  ])(
    'toasts the singular rendered count for %j preserving %j',
    async (facts, keep, confirmed, text) => {
      h.controller.getSessionFacts.mockResolvedValueOnce({ facts })
      if (keep.length)
        h.controller.preserveSessionFacts.mockResolvedValueOnce({ updated_count: confirmed })
      const api = setup()
      await api.deleteSession('b')
      await api.handleDeleteConfirm('delete', undefined, keep as string[])
      expect(h.showToast).toHaveBeenCalledWith(text, 'success')
      expect(String(h.showToast.mock.calls.at(-1)?.[0])).not.toMatch(/Deleted\s{2}|\{count\}|chats/)
    },
  )

  it('loads the preview, then deletes after preserving the ticked facts', async () => {
    const api = setup()
    await api.deleteSession('b')
    expect(api.showDeleteDialog.value).toBe(true)
    expect(api.deleteKBFacts.value).toHaveLength(2)
    expect(h.call).toHaveBeenCalledWith(
      'get',
      '/api/conversation-files/conversation/{session_id}/list',
      { path: { session_id: 'b' } },
    )
    await api.handleDeleteConfirm('delete', undefined, ['f1'])
    expect(h.controller.preserveSessionFacts).toHaveBeenCalledWith('b', ['f1'], true)
    expect(h.controller.deleteChatSession).toHaveBeenCalledWith('b', 'delete', undefined)
    expect(h.showToast).toHaveBeenCalledWith(
      'Deleted 1 chat (facts removed from some, preserved in others)',
      'success',
    )
    expect(api.showDeleteDialog.value).toBe(false)
  })

  it('still deletes when the file list fails, and reports a failed delete', async () => {
    const api = setup()
    h.call.mockRejectedValueOnce(new Error('files down'))
    await api.deleteSession('b')
    expect(api.deleteFileStats.value).toBeNull()
    await api.handleDeleteConfirm('delete')
    expect(h.controller.deleteChatSession).toHaveBeenCalled()
    await api.deleteSession('b')
    h.controller.deleteChatSession.mockRejectedValueOnce(new Error('boom'))
    await api.handleDeleteConfirm('delete')
    expect(h.showToast).toHaveBeenLastCalledWith(en.chat.sidebar.deleteFailed, 'error')
  })

  it('keeps exactly the facts ticked at the last confirm after a refused delete (#24251)', async () => {
    h.controller.getSessionFacts.mockResolvedValueOnce({
      facts: [{ id: 'f1' }, { id: 'f2' }, { id: 'old', important: true }],
    })
    const api = setup()
    await api.deleteSession('b')
    h.controller.deleteChatSession.mockRejectedValueOnce(new Error('refused'))
    h.controller.preserveSessionFacts.mockResolvedValue({ updated_count: 2 })
    await api.handleDeleteConfirm('delete', undefined, ['f1', 'f2'])
    expect(h.controller.preserveSessionFacts.mock.calls).toEqual([
      ['b', ['old'], false],
      ['b', ['f1', 'f2'], true],
    ])
    h.controller.preserveSessionFacts.mockClear()
    h.controller.preserveSessionFacts.mockResolvedValue({ updated_count: 1 })
    await api.handleDeleteConfirm('delete', undefined, ['f1'])
    expect(h.controller.preserveSessionFacts.mock.calls).toEqual([
      ['b', ['f2'], false],
      ['b', ['f1'], true],
    ])
  })

  it('does not delete while an unticked fact stays marked (#24251)', async () => {
    h.controller.getSessionFacts.mockResolvedValue({ facts: [{ id: 'old', preserve: true }] })
    h.controller.preserveSessionFacts.mockResolvedValueOnce({ updated_count: 0 })
    const api = setup()
    await api.deleteSession('b')
    await api.handleDeleteConfirm('delete', undefined, [])
    expect(h.controller.deleteChatSession).not.toHaveBeenCalled()
    expect(h.showToast).toHaveBeenLastCalledWith(en.chat.sidebar.deleteFailed, 'error')
    expect(api.deleteFailures.value).toBe(1)
  })

  it('does not delete when the mark of a ticked fact is refused, and deletes once it is unticked (#24251)', async () => {
    const api = setup()
    await api.deleteSession('b')
    const refused = { updated_count: 1, failed_count: 1, errors: ['Fact f2 cannot be changed by this account'] }
    h.controller.preserveSessionFacts.mockResolvedValueOnce(refused)
    await api.handleDeleteConfirm('delete', undefined, ['f1', 'f2'])
    expect(h.controller.deleteChatSession).not.toHaveBeenCalled()
    expect(h.showToast).toHaveBeenLastCalledWith(en.chat.sidebar.preserveFailed, 'error')
    expect(api.showDeleteDialog.value).toBe(true)

    h.controller.preserveSessionFacts.mockClear()
    await api.handleDeleteConfirm('delete', undefined, ['f1'])
    expect(h.controller.preserveSessionFacts.mock.calls).toEqual([['b', ['f1'], true]]) // f2 carries no mark
    expect(h.controller.deleteChatSession).toHaveBeenCalled()
  })

  const refusal = (updated: number, error: string) => ({ updated_count: updated, failed_count: 1, errors: [error] })

  it('deletes once a fact that was deleted elsewhere is unticked (#24251)', async () => {
    const api = setup()
    await api.deleteSession('b')
    h.controller.getSessionFacts.mockResolvedValue({ facts: [{ id: 'f1' }] }) // f2 is gone
    h.controller.preserveSessionFacts.mockResolvedValue(refusal(0, 'Fact f2 not found'))
    await api.handleDeleteConfirm('delete', undefined, ['f2'])
    expect(h.controller.deleteChatSession).not.toHaveBeenCalled()
    expect(api.deleteKBFacts.value).toEqual([{ id: 'f1' }]) // the dialog no longer offers it

    h.controller.preserveSessionFacts.mockClear()
    await api.handleDeleteConfirm('delete', undefined, [])
    expect(h.controller.preserveSessionFacts).not.toHaveBeenCalled()
    expect(h.controller.deleteChatSession).toHaveBeenCalledTimes(1)
  })

  it('deletes when a kept fact that was deleted elsewhere is unticked (#24251)', async () => {
    h.controller.getSessionFacts.mockResolvedValueOnce({ facts: [{ id: 'old', preserve: true }] })
    const api = setup()
    await api.deleteSession('b')
    h.controller.getSessionFacts.mockResolvedValue({ facts: [] })
    h.controller.preserveSessionFacts.mockResolvedValueOnce(refusal(0, 'Fact old not found'))
    await api.handleDeleteConfirm('delete', undefined, [])
    expect(h.controller.preserveSessionFacts.mock.calls).toEqual([['b', ['old'], false]])
    expect(h.controller.deleteChatSession).toHaveBeenCalledTimes(1)
  })

  it('a failed re-read does not lock the dialog, and a fact that is marked is still released (#24251)', async () => {
    const api = setup()
    await api.deleteSession('b')
    // f1 is marked, f2 is refused, and the read that would tell them apart fails.
    h.controller.preserveSessionFacts.mockResolvedValueOnce(refusal(1, 'Fact f2 cannot be changed by this account'))
    h.controller.getSessionFacts.mockRejectedValueOnce(new Error('kb down'))
    await api.handleDeleteConfirm('delete', undefined, ['f1', 'f2'])
    expect(h.controller.deleteChatSession).not.toHaveBeenCalled()

    h.controller.preserveSessionFacts.mockClear()
    h.controller.preserveSessionFacts.mockResolvedValueOnce(refusal(1, 'Fact f2 cannot be changed by this account'))
    await api.handleDeleteConfirm('delete', undefined, [])
    expect(h.controller.preserveSessionFacts.mock.calls).toEqual([['b', ['f1', 'f2'], false]])
    expect(h.controller.deleteChatSession).toHaveBeenCalledTimes(1)
  })

  it('does not delete when a refused release cannot be checked (#24251)', async () => {
    h.controller.getSessionFacts.mockResolvedValueOnce({ facts: [{ id: 'old', preserve: true }] })
    const api = setup()
    await api.deleteSession('b')
    h.controller.getSessionFacts.mockRejectedValueOnce(new Error('kb down'))
    h.controller.preserveSessionFacts.mockResolvedValueOnce(refusal(0, 'Fact old not found'))
    await api.handleDeleteConfirm('delete', undefined, [])
    expect(h.controller.deleteChatSession).not.toHaveBeenCalled()
    expect(api.showDeleteDialog.value).toBe(true)
  })

  it('asks for no mark on a ticked fact that is kept already (#24251)', async () => {
    h.controller.getSessionFacts.mockResolvedValueOnce({ facts: [{ id: 'old', preserve: true }] })
    const api = setup()
    await api.deleteSession('b')
    await api.handleDeleteConfirm('delete', undefined, ['old'])
    expect(h.controller.preserveSessionFacts).not.toHaveBeenCalled()
    expect(h.controller.deleteChatSession).toHaveBeenCalled()
    expect(h.showToast).toHaveBeenCalledWith('Deleted 1 chat (facts preserved in knowledge base)', 'success')
  })

  it('marks more facts than one request takes in several requests', async () => {
    h.controller.preserveSessionFacts.mockImplementation(async (_id: string, ids: string[]) => ({
      updated_count: ids.length,
    }))
    const ids = Array.from({ length: 150 }, (_, i) => `f${i}`)
    const api = setup()
    await api.deleteSession('b')
    await api.handleDeleteConfirm('delete', undefined, ids)
    expect(h.controller.preserveSessionFacts.mock.calls.map((c) => c[1].length)).toEqual([100, 50])
    expect(h.controller.deleteChatSession).toHaveBeenCalledTimes(1)
  })

  it('names the kept files once, tells the dialog, and keeps it open (#24161)', async () => {
    const api = setup()
    await api.deleteSession('b')
    const detail = { code: 'chat_files_kept', files: ['one.txt'], originals_kept: ['two.txt'] }
    h.controller.deleteChatSession.mockRejectedValueOnce(new HttpError(409, 'Conflict', { detail }))
    await api.handleDeleteConfirm('transfer_shared')
    expect(h.showToast).toHaveBeenCalledTimes(1)
    expect(h.showToast).toHaveBeenLastCalledWith(
      `${en.chat.sidebar.filesKept} Not moved: one.txt. Copied, but the original stayed: two.txt.`,
      'error',
    )
    expect(api.deleteFailures.value).toBe(1)
    expect(api.showDeleteDialog.value).toBe(true)
  })

  it.each([
    ['the server answers with an error', () => Promise.reject(new HttpError(503, 'Service Unavailable'))],
    ['no answer comes', () => Promise.reject(new TypeError('network'))],
    ['fewer marks are confirmed than asked', () => Promise.resolve({ updated_count: 1 })],
  ])('does not delete the chat and says so when %s (#24251)', async (_case, answer) => {
    h.controller.preserveSessionFacts.mockImplementationOnce(answer)
    const api = setup()
    await api.deleteSession('b')
    await api.handleDeleteConfirm('delete', undefined, ['f1', 'f2'])
    expect(h.controller.deleteChatSession).not.toHaveBeenCalled()
    expect(h.showToast).toHaveBeenLastCalledWith(en.chat.sidebar.preserveFailed, 'error')
    expect(api.showDeleteDialog.value).toBe(true)
    expect(api.deleteFailures.value).toBe(1)
  })

  it('keeps a failed preview distinct from an empty one', async () => {
    const api = setup()
    h.controller.getSessionFacts.mockResolvedValueOnce({ facts: [] })
    await api.deleteSession('b')
    expect(api.deletePreviewFailed.value).toBe(false)
    h.controller.getSessionFacts.mockRejectedValueOnce(new Error('kb down'))
    await api.deleteSession('b')
    expect(api.deletePreviewFailed.value).toBe(true)
    expect(api.deleteKBFacts.value).toBeNull()
    expect(h.showToast).toHaveBeenCalledWith(en.chat.sidebar.previewFailed, 'warning')
  })

  it('ignores the previews of a superseded request', async () => {
    const api = setup()
    let release!: (v: unknown) => void
    h.controller.getSessionFacts.mockReturnValueOnce(
      new Promise((resolve) => {
        release = resolve
      }),
    )
    const first = api.deleteSession('a')
    h.controller.getSessionFacts.mockResolvedValueOnce({ facts: [{ id: 'only-b' }] })
    await api.deleteSession('b')
    release({ facts: [{ id: 'from-a' }, { id: 'from-a2' }] })
    await first
    expect(api.deleteTargetSessionId.value).toBe('b')
    expect(api.deleteKBFacts.value).toEqual([{ id: 'only-b' }])
  })

  it('cancelling closes the dialog and forgets the target', async () => {
    const api = setup()
    await api.deleteSession('b')
    api.handleDeleteCancel()
    expect(api.showDeleteDialog.value).toBe(false)
    expect(api.deleteTargetSessionId.value).toBeNull()
  })

  it('deleteCurrentSession targets the open chat', async () => {
    const api = setup()
    api.deleteCurrentSession()
    await vi.waitFor(() => expect(api.deleteTargetSessionId.value).toBe('a'))
  })
})

// #16905: the Company OS surface lists only its company's chats and has no Unassigned group; /chat is unchanged.
describe('company scope of the list', () => {
  const tagged = (id: string, companyId: string) => ({ ...session(id, id), companyId })
  const loose = (id: string) => ({ ...session(id, id), unassigned: true })
  const mixed = () => reactive([tagged('mine', 'CO-A'), tagged('theirs', 'co-b'), loose('stray')])

  it('Company OS shows only the active company chats and no Unassigned group', () => {
    h.store.sessions = mixed()
    h.store.activeChatContext = { company_id: 'co-a' }
    const api = setup()
    expect(api.filteredSessions.value.map((s) => s.id)).toEqual(['mine'])
    expect(api.unassignedSessions.value).toEqual([])
  })

  it('a chat that the server never lists shows on its company page only (#24031)', () => {
    h.store.sessions = reactive([{ ...tagged('ceo', 'co-a'), unlisted: true }, tagged('mine', 'co-a')])
    const api = setup()
    expect(api.filteredSessions.value.map((s) => s.id)).toEqual(['mine'])
    expect(api.listedCount.value).toBe(1)
    h.store.activeChatContext = { company_id: 'co-a' }
    expect(setup().filteredSessions.value.map((s) => s.id)).toEqual(['ceo', 'mine'])
  })

  it('the general sidebar keeps every company chat and its Unassigned group', () => {
    h.store.sessions = mixed()
    const api = setup()
    expect(api.filteredSessions.value.map((s) => s.id)).toEqual(['mine', 'theirs'])
    expect(api.unassignedSessions.value.map((s) => s.id)).toEqual(['stray'])
  })
})
