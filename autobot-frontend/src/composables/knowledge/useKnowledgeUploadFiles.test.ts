// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** #23678: a completed recording with gaps stays listed, is not sent again, and can be picked again. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useKnowledgeUploadFiles } from './useKnowledgeUploadFiles'
import type { UploadFeedback } from './useKnowledgeUploadFeedback'

const uploadInChunks = vi.fn()
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }))
vi.mock('@/models/controllers', () => ({
  useKnowledgeController: () => ({ loadCategories: vi.fn(), loadAllDocuments: vi.fn(), addFileDocument: vi.fn() }),
}))
vi.mock('@/composables/knowledge/useKnowledgeUploadLimit', () => ({
  useKnowledgeUploadLimit: () => ({ maxMb: { value: 10 }, loadLimit: vi.fn(), exceedsLimit: () => false }),
}))
vi.mock('@/composables/knowledge/useChunkedUpload', () => ({
  useChunkedUpload: () => ({
    uploadInChunks, cancelUpload: vi.fn(), loadLimits: vi.fn(), isMedia: () => true,
    maxBytesFor: () => null, uploadAccept: { value: '.mp3' },
  }),
}))

const feedback = {
  begin: vi.fn(), end: vi.fn(), clearError: vi.fn(), showError: vi.fn(),
  // the real one runs its callback when the banner expires: run it at once
  showSuccess: vi.fn((_message: string, after?: () => void) => after?.()),
  startProgress: vi.fn(), completeProgress: vi.fn(), hideProgress: vi.fn(), progress: { percentage: 0, status: '' },
  isSubmitting: { value: false },
} as unknown as UploadFeedback

const talk = () => new File(['x'], 'talk.mp3')
const pick = (files: File[]) => ({ target: { files, value: '' } }) as unknown as Event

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
