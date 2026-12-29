// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** The changes to a conversation's files: create, copy, rename, edit and delete, one or many (#21226). */

import { createLogger } from '@/utils/debugUtils'
import { failureText, hasTarget, tr, type ConversationFileContext } from './conversationFileContext'

const logger = createLogger('useConversationFileChanges')

/** What a change needs from the other parts. */
export interface ChangeDeps {
  loadFiles: () => Promise<void>
  /** Close the preview when it shows one of these files. */
  dropPreviewOf: (fileIds: string[]) => void
}

interface FileChange {
  /** Ask the server for the change in the conversation that wanted it; resolves to whether it was made. */
  send: (session: string) => Promise<boolean>
  /** Bring the page up to date; not called when the user left the conversation meanwhile (#24258). */
  apply: () => Promise<void> | void
  /** The `chat.conversationFiles.*` key of the text for a failure without a reason from the server. */
  failed: string
  /** What the log calls the change. */
  name: string
}

/** Make one change; its error text belongs to the conversation that asked for it (#21159). */
async function runChange(ctx: ConversationFileContext, change: FileChange): Promise<boolean> {
  const session = ctx.currentSessionId()
  const inSession = (): boolean => ctx.currentSessionId() === session
  ctx.error.value = null
  try {
    const done = await change.send(session)
    // After a switch the list, the error and the preview are the new conversation's.
    if (!inSession()) return done
    if (done) await change.apply()
    else ctx.error.value = tr(change.failed)
    return done
  } catch (err: unknown) {
    if (inSession()) ctx.error.value = failureText(err, tr(change.failed))
    logger.error(`${change.name} error:`, err)
    return false
  }
}

interface ChangeAnswer {
  success: boolean
}

const succeeded = async (answer: Promise<ChangeAnswer | null | undefined>): Promise<boolean> =>
  Boolean((await answer)?.success)

/** Create and copy: the server makes a file, so the list is read again. */
function useNewFiles(ctx: ConversationFileContext, { loadFiles }: ChangeDeps) {
  const createFile = async (filename: string, content = '', mimeType = 'text/plain'): Promise<boolean> => {
    if (!ctx.currentSessionId()) {
      ctx.error.value = tr('noSession')
      return false
    }
    const body = { filename, content, mime_type: mimeType }
    const send = (session: string) => succeeded(
      ctx.api.call('post', '/api/conversation-files/conversation/{session_id}/files/create', { path: { session_id: session }, body }),
    )
    return ctx.wrap(() => runChange(ctx, { send, apply: loadFiles, failed: 'createFailed', name: 'Create file' }))
  }

  const copyFile = async (fileId: string, newFilename?: string): Promise<boolean> => {
    if (!hasTarget(ctx, fileId)) return false
    const body = { new_filename: newFilename || null }
    const send = (session: string) => succeeded(
      ctx.api.call('post', '/api/conversation-files/conversation/{session_id}/files/{file_id}/copy', {
        path: { session_id: session, file_id: fileId }, body,
      }),
    )
    return ctx.wrap(() => runChange(ctx, { send, apply: loadFiles, failed: 'copyFailed', name: 'Copy' }))
  }

  return { createFile, copyFile }
}

/** Rename and edit: the file stays, its name or its content changes. */
function useFileEdits(ctx: ConversationFileContext, { loadFiles, dropPreviewOf }: ChangeDeps) {
  const renameFile = async (fileId: string, newFilename: string): Promise<boolean> => {
    if (!hasTarget(ctx, fileId)) return false
    const body = { new_filename: newFilename }
    const send = (session: string) => succeeded(
      ctx.api.call('put', '/api/conversation-files/conversation/{session_id}/files/{file_id}/rename', {
        path: { session_id: session, file_id: fileId }, body,
      }),
    )
    const apply = (): void => {
      const file = ctx.files.value.find((f) => f.file_id === fileId)
      if (file) file.filename = newFilename
      dropPreviewOf([fileId])
    }
    return runChange(ctx, { send, apply, failed: 'renameFailed', name: 'Rename' })
  }

  const updateFileContent = async (fileId: string, content: string): Promise<boolean> => {
    if (!hasTarget(ctx, fileId)) return false
    const send = (session: string) => succeeded(
      ctx.api.call('put', '/api/conversation-files/conversation/{session_id}/files/{file_id}/content', {
        path: { session_id: session, file_id: fileId }, body: { content },
      }),
    )
    return runChange(ctx, { send, apply: loadFiles, failed: 'saveFailed', name: 'Update content' })
  }

  return { renameFile, updateFileContent }
}

const sendDelete = (ctx: ConversationFileContext, session: string, fileId: string): Promise<unknown> =>
  ctx.api.call('delete', '/api/conversation-files/conversation/{session_id}/files/{file_id}', {
    path: { session_id: session, file_id: fileId },
  })

/** Delete each id in the conversation that started the bulk delete; returns the deleted ids and the first failure (#21337). */
async function deleteEach(
  ctx: ConversationFileContext, ids: string[], session: string,
): Promise<{ deleted: string[]; failure: unknown }> {
  const deleted: string[] = []
  let failure: unknown = null
  for (const fid of ids) {
    try {
      await sendDelete(ctx, session, fid)
      deleted.push(fid)
    } catch (err: unknown) {
      failure ??= err
      logger.error('Bulk delete error:', err)
    }
  }
  return { deleted, failure }
}

/** Gets the ids that are gone after a bulk delete, unless the user left the conversation meanwhile. */
export type OnDeleted = (fileIds: string[]) => void

async function deleteFiles(
  ctx: ConversationFileContext, deps: ChangeDeps, ids: string[], onDeleted: OnDeleted,
): Promise<boolean> {
  const session = ctx.currentSessionId()
  const { deleted, failure } = await deleteEach(ctx, ids, session)
  // A switch mid-loop already reset the new conversation's state; only report into the session that asked.
  if (ctx.currentSessionId() !== session) return failure === null
  deps.dropPreviewOf(deleted)
  onDeleted(deleted)
  await deps.loadFiles()
  // The reload may have outlived the conversation: its failure text is not the new conversation's to show.
  if (failure !== null && ctx.currentSessionId() === session) ctx.error.value = failureText(failure, tr('deleteFailed'))
  return failure === null
}

function useFileDeletes(ctx: ConversationFileContext, deps: ChangeDeps) {
  const deleteFile = async (fileId: string): Promise<boolean> => {
    if (!hasTarget(ctx, fileId)) return false
    const send = async (session: string): Promise<boolean> => {
      await sendDelete(ctx, session, fileId)
      return true
    }
    const apply = async (): Promise<void> => {
      ctx.files.value = ctx.files.value.filter((f) => f.file_id !== fileId)
      deps.dropPreviewOf([fileId])
      await deps.loadFiles()
    }
    return ctx.wrap(() => runChange(ctx, { send, apply, failed: 'deleteFailed', name: 'Delete' }))
  }

  return { deleteFile, deleteFiles: (ids: string[], onDeleted: OnDeleted) => deleteFiles(ctx, deps, ids, onDeleted) }
}

export function useConversationFileChanges(ctx: ConversationFileContext, deps: ChangeDeps) {
  return { ...useNewFiles(ctx, deps), ...useFileEdits(ctx, deps), ...useFileDeletes(ctx, deps) }
}
