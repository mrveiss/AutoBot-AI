// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The file half of the Knowledge upload screen (#747, #18244): the picked files, drag and drop,
 * previews, and the parallel upload with one progress line per file. Small files go through the
 * controller; media and files over the single-shot limit use the resumable route (#19713).
 */
import { computed, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useKnowledgeController } from '@/models/controllers'
import { parseTags } from '@/utils/tagHelpers'
import { resetFormFields } from '@/utils/formHelpers'
import { createLogger } from '@/utils/debugUtils'
import { useExpansion } from '@/composables/useExpansion'
import { KNOWLEDGE_UPLOAD_EXTENSIONS } from '@/constants/knowledgeUpload'
import { useKnowledgeUploadLimit } from '@/composables/knowledge/useKnowledgeUploadLimit'
import { useChunkedUpload } from '@/composables/knowledge/useChunkedUpload'
import { storedNote } from '@/composables/knowledge/storedNote'
import type { StoredParts } from '@/models/repositories/KnowledgeRepository'
import type { UploadFeedback } from '@/composables/knowledge/useKnowledgeUploadFeedback'
import {
  detectCategory, generateFileId, getFileExtension, isPreviewableFile, isValidFileType, readFileAsText,
} from '@/composables/knowledge/knowledgeUploadFileUtils'

const logger = createLogger('useKnowledgeUploadFiles')
const PREVIEW_MAX_LENGTH = 2000
const BYTES_PER_MB = 1048576

export interface UploadFileItem {
  id: string
  file: File
  suggestedCategory: string | null
  preview: string | null
  previewAvailable: boolean
  previewTruncated: boolean
  fullContentLength: number | null
  /** `partial`: only some of its parts are stored; it is sent again with the next upload (#24026). */
  status: 'pending' | 'uploading' | 'completed' | 'partial' | 'failed'
  progress: number
  errorMessage: string | null
  /** Time ranges of a recording in which no speech was recognised, e.g. "12:30-13:00". */
  noSpeech: string | null
  /** Why the file isn't simply "uploaded": it was stored already, or only a part of it is. */
  storedNote: string | null
}

/** `accept` is the shared allow-list (`@/constants/knowledgeUpload`) the file input and the resumable route use. */
export function useKnowledgeUploadFiles(feedback: UploadFeedback, accept: string) {
  const { t } = useI18n()
  const controller = useKnowledgeController()
  const { maxMb, loadLimit, exceedsLimit } = useKnowledgeUploadLimit()
  const chunked = useChunkedUpload(accept)
  const { isExpanded, expand, collapseAll } = useExpansion<string>()

  const fileEntry = reactive({ category: '', tagsInput: '' })
  const selectedFiles = ref<UploadFileItem[]>([])
  const fileInput = ref<HTMLInputElement | null>(null)
  const isDragging = ref(false)
  const dragValid = ref(true)
  const dragCounter = ref(0)
  let notice = '' // what the last upload of files said, as the forms share one notice

  /** A completed file stays listed only for what it has to say about itself; it is not sent again. */
  const waitingFiles = () => selectedFiles.value.filter((f) => f.status !== 'completed')
  const waitingCount = computed(() => waitingFiles().length)

  const hasAutoCategories = computed(() => waitingFiles().some((f) => f.suggestedCategory !== null))
  const dropZoneIcon = computed(() => {
    if (isDragging.value) return dragValid.value ? 'download' : 'ban'
    return selectedFiles.value.length > 0 ? 'plus' : 'cloud-upload-alt'
  })

  // ---- drag and drop ----
  const onDragOver = (event: DragEvent) => {
    event.preventDefault()
    if (event.dataTransfer) event.dataTransfer.dropEffect = dragValid.value ? 'copy' : 'none'
  }

  function onDragEnter(event: DragEvent): void {
    event.preventDefault()
    dragCounter.value++
    isDragging.value = true
    const items = event.dataTransfer?.items
    if (items) dragValid.value = Array.from(items).every((item) => item.kind === 'file' && isValidFileType(item.type))
  }

  function onDragLeave(event: DragEvent): void {
    event.preventDefault()
    dragCounter.value--
    if (dragCounter.value === 0) {
      isDragging.value = false
      dragValid.value = true
    }
  }

  function onDrop(event: DragEvent): void {
    event.preventDefault()
    isDragging.value = false
    dragCounter.value = 0
    dragValid.value = true
    void addFiles(Array.from(event.dataTransfer?.files || []))
  }

  function onFileSelect(event: Event): void {
    const target = event.target as HTMLInputElement
    void addFiles(Array.from(target.files || []))
    target.value = '' // the same file can be picked again
  }

  // ---- the picked files ----
  function rejectionOf(file: File): string | null {
    const maxBytes = chunked.maxBytesFor(file.name)
    if (maxBytes ? file.size > maxBytes : exceedsLimit(file.size)) {
      return t('knowledge.upload.errorFileTooLarge', { name: file.name, max: maxBytes ? Math.floor(maxBytes / BYTES_PER_MB) : maxMb.value })
    }
    const ext = getFileExtension(file.name).toLowerCase()
    if (!chunked.isMedia(file.name) && !KNOWLEDGE_UPLOAD_EXTENSIONS.includes(ext)) {
      return t('knowledge.upload.errorUnsupportedFormat', { name: file.name })
    }
    return null
  }

  const isSameFile = (item: UploadFileItem, file: File) => item.file.name === file.name && item.file.size === file.size
  const isDuplicate = (file: File) => waitingFiles().some((f) => isSameFile(f, file))

  function toFileItem(file: File): UploadFileItem {
    return {
      id: generateFileId(), file, suggestedCategory: detectCategory(file.name), preview: null,
      previewAvailable: isPreviewableFile(file.name), previewTruncated: false, fullContentLength: null,
      status: 'pending', progress: 0, errorMessage: null, noSpeech: null, storedNote: null,
    }
  }

  async function addFiles(files: File[]): Promise<void> {
    feedback.clearError()
    for (const file of files) {
      const rejection = rejectionOf(file)
      if (rejection) feedback.showError(rejection)
      if (rejection || isDuplicate(file)) continue
      const item = toFileItem(file)
      if (item.previewAvailable) void loadFilePreview(item)
      // Picking a completed file again replaces its kept row, so it is never listed twice.
      selectedFiles.value = [...selectedFiles.value.filter((f) => !isSameFile(f, file)), item]
    }
  }

  async function loadFilePreview(item: UploadFileItem): Promise<void> {
    try {
      const content = await readFileAsText(item.file)
      item.fullContentLength = content.length
      item.previewTruncated = content.length > PREVIEW_MAX_LENGTH
      item.preview = item.previewTruncated ? content.substring(0, PREVIEW_MAX_LENGTH) : content
    } catch (error) {
      logger.error('Failed to load preview:', error)
      item.previewAvailable = false
    }
  }

  /** A notice about these files goes with the last of them that it is about. */
  function dropNotice(): void {
    if (feedback.noticeMessage.value === notice && !selectedFiles.value.some((f) => f.storedNote)) feedback.noticeMessage.value = ''
  }

  function removeFile(index: number): void {
    const item = selectedFiles.value[index]
    if (item && isExpanded(item.id)) collapseAll()
    if (item) void chunked.cancelUpload(item.file)
    selectedFiles.value.splice(index, 1)
    dropNotice()
  }

  function clearAllFiles(): void {
    selectedFiles.value = []
    dropNotice()
    collapseAll()
    if (fileInput.value) fileInput.value.value = ''
  }

  function toggleFilePreview(fileId: string): void {
    const wasExpanded = isExpanded(fileId)
    collapseAll()
    if (!wasExpanded) expand(fileId)
  }

  // ---- upload ----
  async function uploadOne(item: UploadFileItem, tags: string[]): Promise<void> {
    item.status = 'uploading'
    item.progress = 0
    try {
      let answer: StoredParts | undefined
      const category = fileEntry.category || item.suggestedCategory || 'Uploads'
      const target = chunked.isMedia(item.file.name) ? 'transcript' : 'document' // #19713
      if (target === 'transcript' || exceedsLimit(item.file.size)) {
        const done = await chunked.uploadInChunks(item.file, { target, category, tags }, (percent) => { item.progress = percent })
        item.noSpeech = done.result.no_speech ?? null
        answer = done.result
      } else {
        answer = await controller.addFileDocument(item.file, category, tags, false)
      }
      item.progress = 100
      item.storedNote = storedNote(answer, t, target === 'transcript' ? 'transcribeAgain' : 'uploadAgain')
      item.status = answer?.status === 'partial' ? 'partial' : 'completed'
    } catch (error: unknown) {
      item.status = 'failed'
      item.errorMessage = (error as Error).message || t('knowledge.upload.uploadFailed')
    }
  }

  async function runUploads(batch: UploadFileItem[], tags: string[]): Promise<void> {
    const total = batch.length
    let done = 0
    await Promise.allSettled(
      batch.map(async (item) => {
        await uploadOne(item, tags)
        done++
        feedback.progress.percentage = Math.round((done / total) * 100)
        feedback.progress.status = t('knowledge.upload.progressUploaded', { done, total })
      }),
    )
  }

  /** One sentence for each thing that happened to the files of this upload; only a new, whole file was "uploaded". */
  function summaryOf(batch: UploadFileItem[]): string {
    const count = (matches: (item: UploadFileItem) => boolean) => batch.filter(matches).length
    const failed = count((f) => f.status === 'failed')
    const inPart = count((f) => f.status === 'partial')
    const known = count((f) => f.status === 'completed' && f.storedNote !== null)
    const uploaded = batch.length - failed - inPart - known
    const sentences: string[] = []
    if (failed) sentences.push(t('knowledge.upload.uploadSummaryPartial', { uploaded, failed }))
    else if (uploaded) sentences.push(t('knowledge.upload.uploadSummaryAll', { count: uploaded }, uploaded))
    if (inPart) sentences.push(t('knowledge.upload.uploadSummaryInPart', { count: inPart }, inPart))
    if (known) sentences.push(t('knowledge.upload.uploadSummaryKnown', { count: known }, known))
    return sentences.join(' · ')
  }

  /** Once the result could be read: only files that still say something stay, and their fields with them. */
  function settle(): void {
    selectedFiles.value = selectedFiles.value.filter((f) => f.status !== 'completed' || f.noSpeech || f.storedNote)
    if (waitingFiles().length === 0) resetFormFields(fileEntry)
    feedback.hideProgress()
  }

  async function uploadFiles(): Promise<void> {
    const batch = waitingFiles()
    const total = batch.length
    if (total === 0) return
    feedback.begin()
    feedback.startProgress(t('knowledge.upload.uploadingFiles'), t('knowledge.upload.progressUploaded', { done: 0, total }))
    try {
      await runUploads(batch, parseTags(fileEntry.tagsInput))
      await controller.loadAllDocuments() // one re-read for the batch (#17530)
      const summary = summaryOf(batch)
      const noted = batch.some((f) => f.storedNote !== null)
      feedback.completeProgress(noted ? summary : t('knowledge.upload.uploadComplete'))
      notice = noted ? summary : ''
      if (noted) feedback.showNotice(summary, settle)
      else feedback.showSuccess(summary, settle)
    } catch (error: unknown) {
      feedback.showError((error as Error).message || t('knowledge.upload.errorUploadFiles'))
      feedback.hideProgress()
    } finally {
      feedback.end()
    }
  }

  const onMount = () => {
    controller.loadCategories()
    loadLimit()
    chunked.loadLimits()
  }

  return {
    fileEntry, selectedFiles, waitingCount, fileInput, isDragging, dragValid, hasAutoCategories, dropZoneIcon,
    uploadAccept: chunked.uploadAccept, isFileExpanded: isExpanded,
    onDragOver, onDragEnter, onDragLeave, onDrop, onFileSelect,
    removeFile, clearAllFiles, toggleFilePreview, uploadFiles, onMount,
  }
}
