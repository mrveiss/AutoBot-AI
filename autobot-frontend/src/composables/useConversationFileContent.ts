// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** Reading a conversation's files: the text for the editor, and the bytes as a download (#21226). */

import { requireOk, saveBlob } from '@autobot/ui'
import { createLogger } from '@/utils/debugUtils'
import { failureText, hasTarget, tr, type ConversationFileContext } from './conversationFileContext'

const logger = createLogger('useConversationFileContent')

/** Read something of one file, or null with the reason shown, unless the user left the conversation meanwhile. */
async function readFile<T>(
  ctx: ConversationFileContext, fileId: string, failed: string, name: string, read: (session: string) => Promise<T>,
): Promise<T | null> {
  if (!hasTarget(ctx, fileId)) return null
  const session = ctx.currentSessionId()
  try {
    return await read(session)
  } catch (err: unknown) {
    if (ctx.currentSessionId() === session) ctx.error.value = failureText(err, tr(failed))
    logger.error(`${name} error:`, err)
    return null
  }
}

export function useConversationFileContent(ctx: ConversationFileContext) {
  const downloadFile = async (fileId: string, filename?: string): Promise<void> => {
    await readFile(ctx, fileId, 'downloadFailed', 'Download', async (session) => {
      const response = await ctx.api.callRaw('get', '/api/conversation-files/conversation/{session_id}/download/{file_id}', {
        path: { session_id: session, file_id: fileId },
      })
      const blob = await (await requireOk(response)).blob()
      // Use provided filename or get from file list
      const name = filename || ctx.files.value.find((f) => f.file_id === fileId)?.filename || `file_${fileId}`
      saveBlob(blob, name)
    })
  }

  const getFileContent = (fileId: string): Promise<string | null> =>
    readFile(ctx, fileId, 'readFailed', 'Get content', async (session) => {
      const data = await ctx.api.call('get', '/api/conversation-files/conversation/{session_id}/files/{file_id}/content', {
        path: { session_id: session, file_id: fileId },
      })
      return typeof data?.content === 'string' ? data.content : null
    })

  return { downloadFile, getFileContent }
}

const EDITABLE_TYPES = ['text/', 'application/json', 'application/xml', 'application/javascript']

export const isEditable = (mimeType: string): boolean => EDITABLE_TYPES.some((type) => mimeType.startsWith(type))
