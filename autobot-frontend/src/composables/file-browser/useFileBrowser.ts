// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useFileBrowser Composable
 *
 * Encapsulates all API interactions for the FileBrowser component.
 * Extracted from FileBrowser.vue (#6075) to separate data-fetching from presentation.
 */

import { ref, type Ref } from 'vue'
import { HttpError, httpErrorFrom, useToast } from '@autobot/ui'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import apiClient from '@/utils/ApiClient'
import { getApiBase } from '@/config/ssot-config'
import { useAsyncHandler } from '@/composables/useErrorHandler'
import { deleteQuery, deleteRefusal, type DeleteFlags, type DeleteRefusal } from '@/composables/file-browser/deleteRequest'
import { extractResponseErrorDetail } from '@/utils/errorExtract'
import i18n from '@/i18n'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useFileBrowser')

// ==================== Types ====================

export interface FileBrowserItem {
  name: string
  path: string
  size?: number
  last_modified?: string
  is_dir?: boolean
}

export interface FilePreviewData {
  name: string
  type: string
  url?: string
  content?: string
  fileType: string
  size?: number
}

export interface FileBrowserTreeNode {
  name: string
  path: string
  is_dir?: boolean
  expanded?: boolean
  children?: FileBrowserTreeNode[]
}

// ==================== Composable ====================

/** Form fields of POST /files/upload; the contract test pins these against the route signature (#22015). */
export const UPLOAD_FORM_FIELDS = { file: 'file', path: 'path', overwrite: 'overwrite' } as const

export interface UploadOutcome {
  uploaded: string[]
  failed: Array<{ name: string; reason: string }>
}

/** Upload one file; null on success, else the reason it failed (the server's client-safe `detail`, or a hint). */
async function uploadOne(file: File, path: string, overwrite: boolean): Promise<string | null> {
  const formData = new FormData()
  formData.append(UPLOAD_FORM_FIELDS.file, file)
  formData.append(UPLOAD_FORM_FIELDS.path, path)
  formData.append(UPLOAD_FORM_FIELDS.overwrite, String(overwrite))
  try {
    const response = await fetchWithAuth(`${getApiBase()}/files/upload`, { // fetchWithAuth retained: FormData body — exempt from Wave 5 (#6224)
      method: 'POST',
      body: formData,
    })
    if (response.ok) return null
    // 409: the API's text says to send overwrite=true, which this UI cannot do.
    if (response.status === 409) return i18n.global.t('fileBrowser.browser.uploadAlreadyExists')
    return (await extractResponseErrorDetail(response)) || i18n.global.t('fileBrowser.browser.uploadFailedHint')
  } catch {
    return i18n.global.t('fileBrowser.browser.uploadFailedHint')
  }
}

/** A request token: only the newest request may write its result; `cancel` makes every pending one stale. */
export function latestToken() {
  let current = 0
  return { next: () => ++current, isLatest: (id: number) => id === current, cancel: () => { current++ } }
}

type LatestToken = ReturnType<typeof latestToken>
type PreviewResponse = { type?: string; url?: string; content?: string }

async function loadFileList(
  path: string,
  files: Ref<FileBrowserItem[]>,
  token: LatestToken,
  showToast: (message: string, type: 'error') => void
): Promise<void> {
  const id = token.next()
  try {
    const data = await apiClient.get<{ files?: FileBrowserItem[] }>(
      `${getApiBase()}/files/list?path=${encodeURIComponent(path)}`
    )
    if (token.isLatest(id)) files.value = data.files ?? []
  } catch (error) {
    // a superseded request fails silently and must not clear the newer list; only the latest is reported
    if (!token.isLatest(id)) return
    logger.error('[useFileBrowser] failed to load file list', error)
    files.value = []
    showToast(i18n.global.t('fileBrowser.browser.errorLoadingContents'), 'error')
  }
}

async function loadPreview(
  file: FileBrowserItem,
  getFileType: (name: string) => string,
  previewFile: Ref<FilePreviewData | null>,
  token: LatestToken
): Promise<boolean> {
  const id = token.next()
  let data: PreviewResponse
  try {
    data = await apiClient.get<PreviewResponse>(
      `${getApiBase()}/files/preview?path=${encodeURIComponent(file.path)}`
    )
  } catch (error) {
    // a superseded request fails silently; only the newest one is reported to the caller
    if (!token.isLatest(id)) return false
    throw error
  }
  if (!token.isLatest(id)) return false
  previewFile.value = {
    name: file.name,
    type: data.type ?? '',
    url: data.url,
    content: data.content,
    fileType: getFileType(file.name),
    size: file.size
  }
  return true
}

export function useFileBrowser() {
  const { showToast } = useToast()
  const listToken = latestToken()
  const previewToken = latestToken()
  const files = ref<FileBrowserItem[]>([])
  const directoryTree = ref<FileBrowserTreeNode[]>([])
  const previewFile = ref<FilePreviewData | null>(null)

  // ---- GET /files/list ----
  const { execute: fetchFiles, loading: isLoadingFiles } = useAsyncHandler(
    async (path: string) => {
      await loadFileList(path, files, listToken, showToast)
    },
    {
      logErrors: true,
      errorPrefix: '[useFileBrowser]'
    }
  )

  // ---- GET /files/tree ----
  const { execute: fetchTree, loading: isLoadingTree } = useAsyncHandler(
    async () => {
      const data = await apiClient.get<{ tree?: FileBrowserTreeNode[] }>(`${getApiBase()}/files/tree`)
      directoryTree.value = data.tree ?? []
    },
    {
      onError: () => { directoryTree.value = [] },
      logErrors: true,
      errorPrefix: '[useFileBrowser]'
    }
  )

  // ---- POST /files/upload ----
  // The route takes ONE file per request (form field `file`, plus `path` and `overwrite`), so a
  // selection of N files is N requests. Each file is judged by the route's own validation; a refused
  // file is reported with the server's reason and never stops the others (#22015).
  const { execute: uploadFiles, loading: isUploadingFiles } = useAsyncHandler(
    async (fileList: FileList, path: string, overwrite = false): Promise<UploadOutcome> => {
      const outcome: UploadOutcome = { uploaded: [], failed: [] }
      for (const file of Array.from(fileList)) {
        const reason = await uploadOne(file, path, overwrite)
        if (reason === null) outcome.uploaded.push(file.name)
        else outcome.failed.push({ name: file.name, reason })
      }
      return outcome
    },
    {
      logErrors: true,
      errorPrefix: '[useFileBrowser]'
    }
  )

  // ---- GET /files/preview ----
  const { execute: fetchPreview, loading: isLoadingPreview } = useAsyncHandler(
    async (file: FileBrowserItem, getFileType: (name: string) => string): Promise<boolean> => {
      return loadPreview(file, getFileType, previewFile, previewToken)
    },
    {
      logErrors: true,
      errorPrefix: '[useFileBrowser]',
      throwOnError: true
    }
  )

  // ---- DELETE /files/delete ----
  const { execute: deleteFileOrFolder, loading: isDeletingFile } = useAsyncHandler(
    // Resolves to null when deleted, or to the server's question: that is not an error, so it is not logged as one.
    async (path: string, flags: DeleteFlags = {}): Promise<DeleteRefusal | null> => {
      try {
        const query = deleteQuery(path, flags)
        await apiClient.call('delete', '/api/files/delete', { query })
        return null
      } catch (error) {
        const refusal = deleteRefusal(error)
        if (refusal) return refusal
        throw error
      }
    },
    {
      logErrors: true,
      errorPrefix: '[useFileBrowser]',
      throwOnError: true
    }
  )

  // ---- POST /files/rename ----
  const { execute: renameFileOrFolder, loading: isRenamingFile } = useAsyncHandler(
    async (path: string, newName: string) => {
      const formData = new FormData()
      formData.append('path', path)
      formData.append('new_name', newName)
      const response = await fetchWithAuth(`${getApiBase()}/files/rename`, { // fetchWithAuth retained: FormData body — exempt from Wave 5 (#6224)
        method: 'POST',
        body: formData,
      })
      if (!response.ok) throw await httpErrorFrom(response) // keeps `detail.code`, e.g. root_protected
    },
    {
      logErrors: true,
      errorPrefix: '[useFileBrowser]',
      throwOnError: true
    }
  )

  // ---- POST /files/create_directory ----
  const { execute: createDirectory, loading: isCreatingDirectory } = useAsyncHandler(
    async (parentPath: string, name: string) => {
      const formData = new FormData()
      formData.append('path', parentPath)
      formData.append('name', name)
      const response = await fetchWithAuth(`${getApiBase()}/files/create_directory`, { // fetchWithAuth retained: FormData body — exempt from Wave 5 (#6224)
        method: 'POST',
        body: formData,
      })
      if (!response.ok) throw new HttpError(response.status, response.statusText)
    },
    {
      logErrors: true,
      errorPrefix: '[useFileBrowser]',
      throwOnError: true
    }
  )

  return {
    // State
    files,
    directoryTree,
    previewFile,

    // Loading flags
    isLoadingFiles,
    isLoadingTree,
    isUploadingFiles,
    isLoadingPreview,
    isDeletingFile,
    isRenamingFile,
    isCreatingDirectory,

    // Actions
    fetchFiles,
    fetchTree,
    uploadFiles,
    fetchPreview,
    cancelPreview: previewToken.cancel,
    deleteFileOrFolder,
    renameFileOrFolder,
    createDirectory
  }
}
