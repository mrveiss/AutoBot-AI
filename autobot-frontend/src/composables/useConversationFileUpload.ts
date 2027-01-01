// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** Uploading files into a conversation, with one progress figure for the whole batch (#21226). */

import { ref, type Ref } from 'vue'
import type { UploadProgressEvent } from '@autobot/ui'
import i18n from '@/i18n'
import { createLogger } from '@/utils/debugUtils'
import { failureText, tr, type ConversationFileContext } from './conversationFileContext'
import { useLatestRequest } from './useLatestRequest'

const logger = createLogger('useConversationFileUpload')

/** The progress of a batch that is stored completely, in percent. */
const COMPLETE_PERCENT = 100

/** How long a finished upload's progress stays on the screen. */
const PROGRESS_LINGER_MS = 2000

/** An upload that failed on one file of a batch; `describe` names that file in the user-facing text. */
class UploadFileFailure extends Error {
  constructor(readonly fileName: string, readonly cause: unknown) {
    super(`upload failed: ${fileName}`)
  }
  describe(text: string): string {
    return this.fileName ? `${this.fileName}: ${text}` : text
  }
}

/** One batch on its way: the session that started it, and how many of its files were stored. */
interface UploadBatch {
  files: File[]
  /** Fixed at the start: the rest of a batch must not go into a conversation the user switched to meanwhile. */
  session: string
  /** The reload and the error belong to the session that started the upload (#21159). */
  inSession: () => boolean
  /** The progress figure belongs to the newest upload of that session. */
  owns: () => boolean
  stored: number
}

/** POST one file (the route takes one `file` per request, #22015); false when the server did not store it. */
async function postFile(
  ctx: ConversationFileContext, session: string, file: File, onProgress: (share: number) => void,
): Promise<boolean> {
  const formData = new FormData()
  formData.append('file', file)
  try {
    const data = await ctx.api.call('post', '/api/conversation-files/conversation/{session_id}/upload', {
      path: { session_id: session },
      body: formData,
      headers: { 'Content-Type': 'multipart/form-data' },
      onUploadProgress: (event: UploadProgressEvent) => { if (event.total) onProgress(event.loaded / event.total) },
    })
    return Boolean(data?.success)
  } catch (err: unknown) {
    throw new UploadFileFailure(file.name, err)
  }
}

/** Post the files one after the other; stops at the first one the server did not store. */
async function postEach(ctx: ConversationFileContext, batch: UploadBatch, progress: Ref<number>): Promise<boolean> {
  // By bytes, so a large file moves the bar as far as its part of the batch; a batch of empty files has none.
  const totalBytes = batch.files.reduce((sum, file) => sum + file.size, 0) || 1
  let sentBytes = 0
  for (const file of batch.files) {
    const stored = await postFile(ctx, batch.session, file, (share) => {
      if (batch.owns()) progress.value = Math.round(((sentBytes + share * file.size) * COMPLETE_PERCENT) / totalBytes)
    })
    sentBytes += file.size
    if (!stored) return false
    batch.stored += 1
  }
  return true
}

/** Send the batch; resolves to the text of its failure, or to null when every file was stored. */
async function sendBatch(
  ctx: ConversationFileContext, batch: UploadBatch, progress: Ref<number>,
): Promise<string | null> {
  const unknown = i18n.global.t('chat.input.uploadError.unknown')
  try {
    if (!(await postEach(ctx, batch, progress))) return unknown
    if (batch.owns()) progress.value = COMPLETE_PERCENT
    return null
  } catch (err: unknown) {
    const failure = err instanceof UploadFileFailure ? err : new UploadFileFailure('', err)
    logger.error('Upload error:', failure.cause)
    return failure.describe(failureText(failure.cause, unknown))
  }
}

async function runUpload(
  ctx: ConversationFileContext, batch: UploadBatch, progress: Ref<number>, loadFiles: () => Promise<void>,
): Promise<boolean> {
  const failure = await sendBatch(ctx, batch, progress)
  // Reload for a full batch, and for the files stored before a failure in the middle of one.
  if (batch.stored > 0 && batch.inSession()) await loadFiles()
  // Only now: the reload clears the error, and the user must read why a file is missing (#24258).
  if (failure !== null && batch.inSession()) ctx.error.value = failure
  // Reset progress after a short delay, unless a newer upload or a conversation switch took it over.
  setTimeout(() => { if (batch.owns()) progress.value = 0 }, PROGRESS_LINGER_MS)
  return failure === null
}

export function useConversationFileUpload(ctx: ConversationFileContext, loadFiles: () => Promise<void>) {
  const uploadProgress = ref<number>(0)
  const request = useLatestRequest()

  const uploadFiles = async (fileList: FileList | File[]): Promise<boolean> => {
    const session = ctx.currentSessionId()
    if (!session || !fileList || fileList.length === 0) {
      ctx.error.value = tr(session ? 'noFilesSelected' : 'noSession')
      return false
    }
    ctx.error.value = null
    uploadProgress.value = 0
    const token = request.begin()
    const inSession = (): boolean => ctx.currentSessionId() === session
    const owns = (): boolean => request.isCurrent(token) && inSession()
    const batch = { files: Array.from(fileList), session, inSession, owns, stored: 0 }
    return ctx.wrap(() => runUpload(ctx, batch, uploadProgress, loadFiles))
  }

  const resetUpload = (): void => {
    request.invalidate()
    uploadProgress.value = 0
  }

  return { uploadProgress, uploadFiles, resetUpload }
}
