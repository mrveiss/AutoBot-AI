// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** #23678: a completed recording with gaps stays listed, is not sent again, and can be picked again. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useKnowledgeUploadFiles } from './useKnowledgeUploadFiles'
import type { UploadFeedback } from './useKnowledgeUploadFeedback'

const uploadInChunks = vi.fn()
const addFileDocument = vi.fn()
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/models/controllers', () => ({
  useKnowledgeController: () => ({ loadCategories: vi.fn(), loadAllDocuments: vi.fn(), addFileDocument }),
}))
vi.mock('@/composables/knowledge/useKnowledgeUploadLimit', () => ({
  useKnowledgeUploadLimit: () => ({ maxMb: { value: 10 }, loadLimit: vi.fn(), exceedsLimit: () => false }),
}))
vi.mock('@/composables/knowledge/useChunkedUpload', () => ({
  useChunkedUpload: () => ({
    uploadInChunks, cancelUpload: vi.fn(), loadLimits: vi.fn(), isMedia: (name: string) => name.endsWith('.mp3'),
    maxBytesFor: () => null, uploadAccept: { value: '.mp3' },
  }),
}))

const feedback = {
  begin: vi.fn(), end: vi.fn(), clearError: vi.fn(), showError: vi.fn(),
  // the real one runs its callback when the banner expires: run it at once
  showSuccess: vi.fn((_message: string, after?: () => void) => after?.()),
  showNotice: vi.fn((_message: string, after?: () => void) => after?.()),
  startProgress: vi.fn(), completeProgress: vi.fn(), hideProgress: vi.fn(), progress: { percentage: 0, status: '' },
  noticeMessage: { value: '' },
  isSubmitting: { value: false },
} as unknown as UploadFeedback

const talk = () => new File(['x'], 'talk.mp3')
const notes = () => new File(['x'], 'notes.txt')
const pick = (files: File[]) => ({ target: { files, value: '' } }) as unknown as Event

describe('useKnowledgeUploadFiles and a file that was not simply added (#24026)', () => {
  const IN_PART = { status: 'partial', chunks_stored: 3, chunks_total: 9, reused_parts: 0 }
  const STORED_IN_PART = 'knowledge.upload.storedInPart knowledge.upload.uploadAgain'
  const isSummary = (key: string) => [`knowledge.upload.${key}`, expect.any(Function)]

  async function uploadedWith(...results: object[]) {
    vi.mocked(feedback.showSuccess).mockClear()
    vi.mocked(feedback.showNotice).mockClear()
    addFileDocument.mockReset() // a document sent in one request: only that is answered `partial`
    for (const result of results) addFileDocument.mockResolvedValueOnce(result)
    const files = useKnowledgeUploadFiles(feedback, '.mp3')
    files.fileEntry.category = 'Talks'
    files.onFileSelect(pick([notes()]))
    await files.uploadFiles()
    return files
  }
  const rows = (files: ReturnType<typeof useKnowledgeUploadFiles>) =>
    files.selectedFiles.value.map((f) => [f.status, f.storedNote])

  it('keeps a file stored in part with its fields, and sends it again', async () => {
    const files = await uploadedWith(IN_PART, { status: 'success', chunks_stored: 9, chunks_total: 9, reused_parts: 3 })
    expect(rows(files)).toEqual([['partial', STORED_IN_PART]])
    expect(files.waitingCount.value).toBe(1)
    expect(files.fileEntry.category).toBe('Talks')
    expect(feedback.showSuccess).not.toHaveBeenCalled()
    expect(vi.mocked(feedback.showNotice).mock.lastCall).toEqual(isSummary('uploadSummaryInPart'))

    await files.uploadFiles()
    expect(addFileDocument).toHaveBeenCalledTimes(2)
    expect(files.selectedFiles.value).toEqual([])
    expect(files.fileEntry.category).toBe('')
    expect(vi.mocked(feedback.showSuccess).mock.lastCall).toEqual(isSummary('uploadSummaryAll'))
  })

  it('keeps what is known about a file when the next try fails', async () => {
    const files = await uploadedWith(IN_PART)
    addFileDocument.mockRejectedValueOnce(new Error('offline'))
    await files.uploadFiles()
    expect(rows(files)).toEqual([['failed', STORED_IN_PART]])
    expect(files.waitingCount.value).toBe(1)
  })

  it('takes its notice along when the files are cleared, and leaves another form\'s', async () => {
    const files = await uploadedWith(IN_PART)
    feedback.noticeMessage.value = 'about a text'
    files.clearAllFiles()
    expect(feedback.noticeMessage.value).toBe('about a text')

    const again = await uploadedWith(IN_PART)
    feedback.noticeMessage.value = 'knowledge.upload.uploadSummaryInPart'
    again.clearAllFiles()
    expect(feedback.noticeMessage.value).toBe('')
  })

  it('says so when a repeat stored nothing new', async () => {
    const files = await uploadedWith({ ...IN_PART, reused_parts: 3 })
    expect(rows(files)).toEqual([['partial', 'knowledge.upload.nothingNewStored knowledge.upload.uploadAgain']])
  })

  it('does not count a file that was there already as uploaded, and does not send it again', async () => {
    const files = await uploadedWith({ status: 'duplicate', chunks_stored: 9, chunks_total: 9, reused_parts: 9 })
    expect(rows(files)).toEqual([['completed', 'knowledge.upload.alreadyStored']])
    expect(files.waitingCount.value).toBe(0)
    expect(vi.mocked(feedback.showNotice).mock.lastCall).toEqual(isSummary('uploadSummaryKnown'))
  })
})

describe('useKnowledgeUploadFiles and a recording with gaps', () => {
  beforeEach(() => {
    uploadInChunks.mockReset().mockResolvedValue({ result: { no_speech: '12:30-13:00' } })
  })

  async function uploaded() {
    const files = useKnowledgeUploadFiles(feedback, '.mp3')
    files.onFileSelect(pick([talk()]))
    await files.uploadFiles()
    return files
  }

  it('keeps the file with its ranges and does not count or send it again', async () => {
    const files = await uploaded()
    expect(files.selectedFiles.value.map((f) => f.noSpeech)).toEqual(['12:30-13:00'])
    expect(files.waitingCount.value).toBe(0)
    await files.uploadFiles()
    expect(uploadInChunks).toHaveBeenCalledTimes(1)
  })

  it('drops an upload without gaps when the success banner expires and keeps one with them', async () => {
    uploadInChunks.mockReset()
    uploadInChunks.mockResolvedValueOnce({ result: {} }).mockResolvedValueOnce({ result: { no_speech: '12:30-13:00' } })
    const files = useKnowledgeUploadFiles(feedback, '.mp3')
    files.onFileSelect(pick([new File(['x'], 'whole.mp3'), talk()]))
    await files.uploadFiles()
    expect(files.selectedFiles.value.map((f) => f.file.name)).toEqual(['talk.mp3'])
  })

  it('replaces the kept row when the same file is picked again', async () => {
    const files = await uploaded()
    files.onFileSelect(pick([talk()]))
    expect(files.selectedFiles.value.map((f) => f.status)).toEqual(['pending'])
    expect(files.waitingCount.value).toBe(1)
  })

  it('offers no automatic categories for a suggestion that only the kept file has', async () => {
    const files = useKnowledgeUploadFiles(feedback, '.mp3')
    files.onFileSelect(pick([new File(['x'], 'guide.mp3')]))
    expect(files.hasAutoCategories.value).toBe(true)
    await files.uploadFiles()
    files.onFileSelect(pick([talk()]))
    expect(files.selectedFiles.value.map((f) => f.status)).toEqual(['completed', 'pending'])
    expect(files.hasAutoCategories.value).toBe(false)
  })

  it('lets the kept row be removed', async () => {
    const files = await uploaded()
    files.removeFile(0)
    expect(files.selectedFiles.value).toEqual([])
  })
})
