// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Behaviour parity for the composer's attachments, moved out of ChatInput.vue (#18243): a refused file is
 * named in the list with the reason, files upload in parallel, a failed upload keeps its row for a retry, and only server
 * ids reach a send (#20195).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { nextTick } from 'vue'

const m = vi.hoisted(() => ({
  showToast: vi.fn(), post: vi.fn(), ensure: vi.fn(), cancel: vi.fn(),
  limit: null as number | null, // the server's, null while it has not said
  store: null as unknown as { currentSessionId: string | null; sessions: Array<{ id: string }> }, // a reactive store, built by the mock below
}))

vi.mock('vue-i18n', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-i18n')>()),
  useI18n: () => ({ t: (k: string, p?: Record<string, unknown>) => (p ? `${k}:${JSON.stringify(p)}` : k) }),
}))
vi.mock('@autobot/ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@autobot/ui')>()),
  useToast: () => ({ showToast: m.showToast }),
}))
vi.mock('@/stores/useChatStore', async () => {
  const { reactive } = await import('vue')
  m.store = reactive({ currentSessionId: 'session-1' as string | null, sessions: [{ id: 'session-1' }, { id: 'session-2' }, { id: 'created' }] })
  return { useChatStore: () => m.store }
})
vi.mock('@/models/controllers', () => ({ useChatController: () => ({}) }))
vi.mock('@/stores/useRuntimeFeaturesStore', () => ({ useRuntimeFeaturesStore: () => ({ chatAttachmentMaxBytes: m.limit }) }))
vi.mock('@/utils/formatHelpers', () => ({ formatFileSize: (n: number) => `${n}B` }))
vi.mock('@/utils/conversationFileUpload', () => ({
  postConversationUpload: m.post,
  ensureUploadSession: m.ensure,
  describeUploadError: (e: Error) => `described:${e.message}`,
  uploadEtaSeconds: () => 3,
  ConversationUploadError: class extends Error {},
}))
vi.mock('@/composables/useUploadCancel', () => ({
  isUploadCancelled: (e: { cancelled?: boolean } | undefined) => e?.cancelled === true,
  useUploadCancel: () => {
    const aborts = new Map<string, AbortController>()
    return {
      begin: (u: { id: string }) => { const c = new AbortController(); aborts.set(u.id, c); return c.signal },
      settle: (u: { id: string }) => { aborts.delete(u.id); return false },
      isCancellable: (u: { id: string }) => aborts.has(u.id),
      cancel: (id: string) => { m.cancel(id); aborts.get(id)?.abort() },
    }
  },
}))

import { useComposerUploads } from '../useComposerUploads'

const LIMIT = 4096

beforeEach(() => {
  m.limit = LIMIT
  Object.values(m).forEach((f) => { if (typeof f === 'function') f.mockReset() })
  m.ensure.mockResolvedValue('session-1')
  m.store.currentSessionId = 'session-1'
  vi.useRealTimers()
})

describe('useComposerUploads', () => {
  it('names each refused file in the list with its reason, and uploads none of them', () => {
    const u = useComposerUploads()
    u.showRefused([{ file: new File(['x'], 'big.pdf'), reason: 'size' }, { file: new File(['x'], 'a.exe'), reason: 'type' }])
    expect(u.uploadProgress.value.map((row) => [row.filename, row.phase, row.refused, row.file, row.error])).toEqual([
      ['big.pdf', 'failed', true, undefined, `chat.input.refusedSize:{"max":"${LIMIT}B"}`],
      ['a.exe', 'failed', true, undefined, 'chat.input.refusedType'],
    ])
    expect(u.attachedFiles.value).toEqual([])
    expect(u.hasPendingUploads.value).toBe(false) // a refused file holds back no send
    expect(m.post).not.toHaveBeenCalled()
  })

  it('takes its size limit from the server, and checks and names none while that is unknown', () => {
    const known = useComposerUploads()
    expect([known.maxFileBytes.value, known.dropHint.value]).toEqual([LIMIT, `chat.input.dropHint:{"max":"${LIMIT}B"}`])
    m.limit = null
    const unknown = useComposerUploads()
    expect([unknown.maxFileBytes.value, unknown.dropHint.value]).toEqual([undefined, 'chat.input.dropHintTypes'])
  })

  it('says a refused file with its name for the screen reader', () => {
    const { refusalText } = useComposerUploads()
    expect(refusalText({ file: new File(['x'], 'big.pdf'), reason: 'size' })).toBe(`chat.input.fileTooLarge:{"name":"big.pdf","max":"${LIMIT}B"}`)
    expect(refusalText({ file: new File(['x'], 'a.exe'), reason: 'type' })).toBe('chat.input.refusedTypeNamed:{"name":"a.exe"}')
  })

  it('a refused row goes with the next files, or when it is dismissed; a failed upload stays', async () => {
    m.post.mockRejectedValue(new Error('boom'))
    const u = useComposerUploads()
    const refused = { file: new File(['x'], 'a.exe'), reason: 'type' as const }
    const rows = () => u.uploadProgress.value.map((row) => row.filename)
    await u.uploadFiles([new File(['a'], 'a.txt')])
    u.showRefused([refused])
    expect(rows()).toEqual(['a.txt', 'a.exe'])
    await u.uploadFiles([new File(['b'], 'b.txt')])
    expect(rows()).toEqual(['a.txt', 'b.txt'])
    u.dismissUpload(u.uploadProgress.value[0].id)
    expect(rows()).toEqual(['b.txt'])
  })

  it('attaches a file once uploaded and maps it to its server id', async () => {
    m.post.mockResolvedValue({ file_info: { file_id: 'srv-1' }, upload_id: 'up-1' })
    const u = useComposerUploads()
    const file = new File(['a'], 'a.txt')
    await u.uploadFiles([file])
    expect(u.attachedFiles.value).toEqual([file])
    expect(u.serverFileIds([file])).toEqual(['srv-1'])
    expect(u.serverFileIds([new File(['b'], 'b.txt')])).toEqual([]) // an unuploaded file contributes no id
    expect(u.uploadProgress.value[0].phase).toBe('complete')
  })

  it('uploads every file in parallel, through one session: both requests start before either finishes', async () => {
    const finish: Array<(v: unknown) => void> = []
    m.post.mockImplementation(() => new Promise((resolve) => { finish.push(resolve) }))
    const u = useComposerUploads()
    const selecting = u.uploadFiles([new File(['a'], 'a.txt'), new File(['b'], 'b.txt')])
    await vi.waitFor(() => expect(m.post).toHaveBeenCalledTimes(2)) // a sequential upload would have started one
    finish.forEach((resolve) => resolve({ file_info: { file_id: 'f' } }))
    await selecting
    expect(u.attachedFiles.value).toHaveLength(2)
  })

  it('keeps each chat its own attachments: A -> B -> A restores the files', async () => {
    m.post.mockResolvedValue({ file_info: { file_id: 'srv-1' } })
    const u = useComposerUploads()
    const file = new File(['a'], 'a.txt')
    await u.uploadFiles([file])
    m.store.currentSessionId = 'session-2'
    expect(u.attachedFiles.value).toEqual([]) // B shows none of A's
    expect(u.serverFileIds([file])).toEqual([]) // and a send in B carries none of A's ids
    m.store.currentSessionId = 'session-1'
    expect(u.attachedFiles.value).toEqual([file])
    expect(u.serverFileIds([file])).toEqual(['srv-1'])
  })

  it('an upload that finishes while another chat is open lands in its own chat, not the open one', async () => {
    let finish!: (v: unknown) => void
    m.post.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const u = useComposerUploads()
    const file = new File(['a'], 'a.txt')
    const selecting = u.uploadFiles([file])
    await vi.waitFor(() => expect(m.post).toHaveBeenCalled())
    m.store.currentSessionId = 'session-2' // the upload keeps going; nothing is aborted
    finish({ file_info: { file_id: 'srv-1' } })
    await selecting
    expect(m.cancel).not.toHaveBeenCalled()
    expect(u.attachedFiles.value).toEqual([]) // not in B
    m.store.currentSessionId = 'session-1'
    expect(u.attachedFiles.value).toEqual([file]) // in A
  })

  it('a chat created by the upload itself keeps the file', async () => {
    m.store.currentSessionId = null
    m.ensure.mockImplementation(async () => { m.store.currentSessionId = 'created'; return 'created' })
    m.post.mockResolvedValue({ file_info: { file_id: 'srv-1' } })
    const u = useComposerUploads()
    const file = new File(['a'], 'a.txt')
    await u.uploadFiles([file])
    await nextTick()
    expect(u.attachedFiles.value).toEqual([file])
    expect(u.serverFileIds([file])).toEqual(['srv-1'])
  })

  it('keeps a failed upload as an error row, with the described reason, and attaches nothing', async () => {
    m.post.mockRejectedValue(new Error('boom'))
    const u = useComposerUploads()
    await u.uploadFiles([new File(['a'], 'a.txt')])
    expect(u.attachedFiles.value).toEqual([])
    expect(u.uploadProgress.value[0]).toMatchObject({ phase: 'failed', error: 'described:boom', progress: 0 })
  })

  it('a retry that succeeds attaches the file once', async () => {
    m.post.mockRejectedValueOnce(new Error('boom')).mockResolvedValue({ file_info: { file_id: 'srv-2' } })
    const u = useComposerUploads()
    const file = new File(['a'], 'a.txt')
    await u.uploadFiles([file])
    await u.retryUpload(u.uploadProgress.value[0].id)
    await u.retryUpload(u.uploadProgress.value[0].id)
    expect(u.attachedFiles.value).toEqual([file])
  })

  it('blocks a send while a selection uploads, and releases it when it settles', async () => {
    let finish!: (v: unknown) => void
    m.post.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const u = useComposerUploads()
    const selecting = u.uploadFiles([new File(['a'], 'a.txt')])
    await Promise.resolve()
    expect(u.hasPendingUploads.value).toBe(true)
    finish({ file_info: { file_id: 'f' } })
    await selecting
    expect(u.hasPendingUploads.value).toBe(false)
  })

  it('a retry attaches a different file that shares a name with an attached one', async () => {
    m.post.mockResolvedValueOnce({ file_info: { file_id: 'one' } }).mockRejectedValueOnce(new Error('boom')).mockResolvedValue({ file_info: { file_id: 'two' } })
    const u = useComposerUploads()
    const first = new File(['a'], 'report.txt')
    const second = new File(['b'], 'report.txt')
    await u.uploadFiles([first])
    await u.uploadFiles([second])
    await u.retryUpload(u.uploadProgress.value.find((r) => r.phase === 'failed')!.id)
    expect(u.attachedFiles.value).toEqual([first, second])
  })

  it('removes one attached file and clears them all', async () => {
    m.post.mockResolvedValue({ file_info: { file_id: 'f' } })
    const u = useComposerUploads()
    await u.uploadFiles([new File(['a'], 'a.txt'), new File(['b'], 'b.txt')])
    u.removeFile(0)
    expect(u.attachedFiles.value.map((f) => f.name)).toEqual(['b.txt'])
    u.clearAllFiles()
    expect(u.attachedFiles.value).toEqual([])
  })

  it('deleting a chat drops its attachments, so nothing keeps its files alive', async () => {
    m.post.mockResolvedValue({ file_info: { file_id: 'srv-1' } })
    const u = useComposerUploads()
    await u.uploadFiles([new File(['a'], 'a.txt')])
    expect(u.chatsWithFiles.value).toEqual(['session-1'])
    m.store.sessions = m.store.sessions.filter((s) => s.id !== 'session-1') // the chat is deleted
    await nextTick()
    expect(u.chatsWithFiles.value).toEqual([])
  })

  it('clearing, removing the last file or restoring nothing leaves no empty entry', async () => {
    m.post.mockResolvedValue({ file_info: { file_id: 'f' } })
    const u = useComposerUploads()
    await u.uploadFiles([new File(['a'], 'a.txt'), new File(['b'], 'b.txt')])
    u.removeFile(0)
    expect(u.chatsWithFiles.value).toEqual(['session-1'])
    u.removeFile(0)
    expect(u.chatsWithFiles.value).toEqual([])
    await u.uploadFiles([new File(['c'], 'c.txt')])
    u.clearAllFiles()
    expect(u.chatsWithFiles.value).toEqual([])
    u.restoreFiles('session-2', [])
    expect(u.chatsWithFiles.value).toEqual([])
  })

  it('restoreFiles returns files to the chat they were taken from, ahead of what it holds now', async () => {
    m.post.mockResolvedValue({ file_info: { file_id: 'f' } })
    const u = useComposerUploads()
    const taken = new File(['a'], 'a.txt')
    const later = new File(['b'], 'b.txt')
    await u.uploadFiles([later])
    u.restoreFiles('session-1', [taken])
    expect(u.attachedFiles.value).toEqual([taken, later])
    m.store.currentSessionId = 'session-2'
    expect(u.attachedFiles.value).toEqual([])
  })
})
