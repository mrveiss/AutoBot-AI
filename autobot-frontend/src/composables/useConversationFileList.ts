// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** The list of a conversation's files and its statistics: loading and resetting (#21226). */

import { computed, ref, type Ref } from 'vue'
import { createLogger } from '@/utils/debugUtils'
import { formatFileSize } from '@/utils/formatHelpers'
import { mapFileList } from '@/utils/conversationFileList'
import {
  failureText, tr, type ConversationFile, type ConversationFileContext, type FileStats,
} from './conversationFileContext'
import { useLatestRequest } from './useLatestRequest'

const logger = createLogger('useConversationFileList')

const emptyStats = (): FileStats => ({ total_files: 0, total_size_bytes: 0, uploads_count: 0, generated_count: 0 })

/** Ask for the list and store the reply, as long as `owns()` says it is still wanted. */
async function fetchList(
  ctx: ConversationFileContext, session: string, stats: Ref<FileStats>, owns: () => boolean,
): Promise<void> {
  const base = ctx.conversationApi()
  try {
    const data = await ctx.api.call('get', '/api/conversation-files/conversation/{session_id}/list', {
      path: { session_id: session },
    })
    if (data && owns()) {
      const mapped = mapFileList(data, base)
      ctx.files.value = mapped.files
      stats.value = mapped.stats
    }
  } catch (err: unknown) {
    if (owns()) ctx.error.value = failureText(err, tr('loadFailed'))
    logger.error('Load error:', err)
  }
}

function useListFigures(files: Ref<ConversationFile[]>, stats: Ref<FileStats>) {
  return {
    hasFiles: computed(() => files.value.length > 0),
    totalSizeFormatted: computed(() => formatFileSize(stats.value.total_size_bytes)),
  }
}

/**
 * Only the latest request may write: a reply for a conversation the user left, or an older one, is dropped.
 * `listLoading` is true while that request is in flight; a superseded one never clears it (#21159).
 */
export function useConversationFileList(ctx: ConversationFileContext) {
  const stats = ref<FileStats>(emptyStats())
  const listLoading = ref(false)
  const request = useLatestRequest()
  const dropRequest = (): void => {
    request.invalidate()
    listLoading.value = false
  }

  const loadFiles = async (): Promise<void> => {
    const session = ctx.currentSessionId()
    if (!session) {
      dropRequest()
      ctx.error.value = tr('noSession')
      return
    }
    ctx.error.value = null
    const token = request.begin()
    listLoading.value = true
    await fetchList(ctx, session, stats, () => request.isCurrent(token) && session === ctx.currentSessionId())
    if (request.isCurrent(token)) listLoading.value = false
  }

  const resetList = (): void => {
    dropRequest()
    ctx.files.value = []
    stats.value = emptyStats()
  }
  return { stats, listLoading, loadFiles, resetList, ...useListFigures(ctx.files, stats) }
}
