// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** How the file list is looked at: search, sort order and the selected files (#21226). */

import { computed, ref, type Ref } from 'vue'
import type { ConversationFile, ConversationFileContext } from './conversationFileContext'
import type { OnDeleted } from './useConversationFileChanges'
import { useBatchSelection } from './useBatchSelection'

/** Issue #70: Sort options for file list */
export type SortField = 'name' | 'date' | 'size' | 'type'
export type SortDirection = 'asc' | 'desc'

const COMPARE: Record<SortField, (a: ConversationFile, b: ConversationFile) => number> = {
  name: (a, b) => a.filename.localeCompare(b.filename),
  size: (a, b) => a.size_bytes - b.size_bytes,
  type: (a, b) => (a.mime_type || '').localeCompare(b.mime_type || ''),
  date: (a, b) => new Date(a.upload_timestamp).getTime() - new Date(b.upload_timestamp).getTime(),
}

/** The files whose name contains the search text, in the chosen order. */
export function useConversationFileSort(files: Ref<ConversationFile[]>) {
  const searchQuery = ref('')
  const sortField = ref<SortField>('date')
  const sortDirection = ref<SortDirection>('desc')

  const sortedFiles = computed(() => {
    const q = searchQuery.value.toLowerCase()
    const sign = sortDirection.value === 'asc' ? 1 : -1
    return files.value
      .filter((f) => f.filename.toLowerCase().includes(q))
      .sort((a, b) => sign * COMPARE[sortField.value](a, b))
  })

  const setSort = (field: SortField): void => {
    if (sortField.value === field) {
      sortDirection.value = sortDirection.value === 'asc' ? 'desc' : 'asc'
    } else {
      sortField.value = field
      sortDirection.value = field === 'name' ? 'asc' : 'desc'
    }
  }

  return { searchQuery, sortField, sortDirection, sortedFiles, setSort }
}

/**
 * The selected files among the ones on the screen, on the shared `useBatchSelection` (#5322). `shown` is its source:
 * a file that the search hides is not selected as long as it is hidden, so a bulk delete removes only files the user
 * sees, and as many as the count says (#24258).
 */
export function useConversationFileSelection(
  ctx: ConversationFileContext,
  shown: Ref<ConversationFile[]>,
  deleteFiles: (ids: string[], onDeleted: OnDeleted) => Promise<boolean>,
) {
  const selection = useBatchSelection<ConversationFile, string>(shown, (f) => f.file_id)
  const selectedFileIds = computed(() => new Set(selection.selectedItems.value.map((f) => f.file_id)))
  const selectedCount = computed(() => selectedFileIds.value.size)
  const allSelected = computed(() => selectedCount.value > 0 && selectedCount.value === shown.value.length)

  const selectAllFiles = (): void => {
    if (allSelected.value) selection.clear()
    else selection.selectAll()
  }

  const deleteSelectedFiles = async (): Promise<boolean> => {
    const ids = Array.from(selectedFileIds.value)
    if (ids.length === 0) return false
    ctx.error.value = null
    return ctx.wrap(() => deleteFiles(ids, (deleted) => deleted.forEach((id) => selection.deselectByKey(id))))
  }

  return {
    selectedFileIds, selectedCount, allSelected,
    toggleFileSelection: (fileId: string): void => selection.toggleByKey(fileId),
    clearSelection: selection.clear,
    selectAllFiles,
    deleteSelectedFiles,
  }
}
