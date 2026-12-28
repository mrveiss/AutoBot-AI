// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Vue Composable for Conversation-Specific File Management
 *
 * Provides reactive state and methods for managing files attached to chat conversations.
 * Integrates with ConversationFileManager backend for per-session file operations.
 *
 * This module only puts the parts together (#21226): `useConversationFileList` loads, `useConversationFileUpload`
 * uploads, `useConversationFileContent` reads, `useConversationFileChanges` creates, edits and deletes,
 * `useConversationFileView` sorts and selects, and `useConversationFilePreview` previews.
 */

import { computed, type MaybeRefOrGetter } from 'vue'
import type { IconName } from '@/components/ui/Icon.vue'
import { formatFileSize } from '@/utils/formatHelpers'
import { getFileIconNameByMimeType } from '@/utils/iconMappings'
import { createConversationFileContext, failureText, tr } from './conversationFileContext'
import { useConversationFileChanges } from './useConversationFileChanges'
import { isEditable, useConversationFileContent } from './useConversationFileContent'
import { useConversationFileList } from './useConversationFileList'
import { useConversationFilePreview, isPreviewable } from './useConversationFilePreview'
import { useConversationFileUpload } from './useConversationFileUpload'
import { useConversationFileSelection, useConversationFileSort } from './useConversationFileView'

export type { ConversationFile, FileStats } from './conversationFileContext'
export type { PreviewPane } from './useConversationFilePreview'
export type { SortDirection, SortField } from './useConversationFileView'

// #9724: consumed by <Icon :name="..."> (ChatFilePanel) — must return an
// SVG IconName; the previous FA class strings rendered empty SVGs.
const getFileIcon = (mimeType: string): IconName => getFileIconNameByMimeType(mimeType)

/**
 * Composable for conversation file management operations
 *
 * @param sessionIdSource - Chat session ID (string, ref or getter); resolved on every call
 */
export function useConversationFiles(sessionIdSource: MaybeRefOrGetter<string>) {
  const ctx = createConversationFileContext(sessionIdSource)
  const { listLoading, resetList, ...list } = useConversationFileList(ctx)
  const { resetUpload, ...upload } = useConversationFileUpload(ctx, list.loadFiles)
  const content = useConversationFileContent(ctx)
  const { dropPreviewOf, ...pane } = useConversationFilePreview({ ...ctx, ...content, tr, failureText })
  const { deleteFiles, ...changes } = useConversationFileChanges(ctx, { loadFiles: list.loadFiles, dropPreviewOf })
  const { clearSelection, ...selection } = useConversationFileSelection(ctx, deleteFiles)

  /**
   * Conversation switch (#21159): drop everything that belongs to the previous conversation at once, and revoke
   * the in-flight list/upload/preview requests so none of their replies can land in the new one.
   */
  const resetForSession = (): void => {
    resetList()
    resetUpload()
    ctx.resetOps()
    clearSelection()
    pane.closePreview()
  }

  return {
    files: ctx.files, error: ctx.error,
    loading: computed(() => ctx.opLoading.value || listLoading.value),
    clearError: (): void => { ctx.error.value = null },
    resetForSession,
    ...list, ...upload, ...content, ...pane, ...changes, ...selection, ...useConversationFileSort(ctx.files),
    getFileIcon, formatFileSize, isPreviewable, isEditable,
  }
}
