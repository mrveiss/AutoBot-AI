// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { ref } from 'vue'
import { createLogger } from '@autobot/ui'
import { autobotApiErrorMessage, createAutobotBackendClient } from '@/composables/useAutobotApi'
import i18n from '@/i18n'

const logger = createLogger('useFileSandbox')

/** One node of GET /sandbox/files/tree (`build_directory_tree`, api/files.py). */
export interface SandboxTreeNode {
  name: string
  path: string
  type: 'file' | 'directory'
  size?: number
  extension?: string | null
  children?: SandboxTreeNode[]
}

/** `file_info` of GET /sandbox/files/view/{path} (api/schemas_system.py FileInfo). */
export interface SandboxFileInfo {
  name: string
  path: string
  is_directory: boolean
  size: number | null
  mime_type: string | null
  last_modified: string
  permissions: string
  extension: string | null
}

export interface SandboxFileView {
  file_info: SandboxFileInfo
  content: string | null
  is_text: boolean
}

export interface SandboxStats {
  sandbox_root: string
  total_files: number
  total_directories: number
  total_size: number
  total_size_mb: number
  max_file_size_mb: number
  allowed_extensions: string[]
}

export interface SandboxPreview {
  type: string
  url: string
  content: string | null
  mime_type: string | null
  size: number
  name: string
}

const API = '/sandbox/files'

export function useFileSandbox() {
  const api = createAutobotBackendClient()

  // null until a read has succeeded, so "not read" is never shown as an empty sandbox.
  const tree = ref<SandboxTreeNode[] | null>(null)
  const stats = ref<SandboxStats | null>(null)
  const loading = ref(false)
  const error = ref<string | null>(null)
  let running = 0

  /** `loading` stays true until the last of the calls in flight ends. */
  async function wrap<T>(work: () => Promise<T>): Promise<T> {
    running += 1
    loading.value = true
    try {
      return await work()
    } finally {
      running -= 1
      loading.value = running > 0
    }
  }

  const viewFile = async (path: string): Promise<SandboxFileView | null> => {
    error.value = null
    try {
      return (await api.get(`${API}/view/${encodeURIComponent(path)}`)) as SandboxFileView
    } catch (err: unknown) {
      error.value = autobotApiErrorMessage(err, i18n.global.t('settings.sandboxFiles.errors.viewFile'))
      logger.error('View file error:', err)
      return null
    }
  }

  const previewFile = async (path: string): Promise<SandboxPreview | null> => {
    error.value = null
    try {
      return (await api.get(`${API}/preview?path=${encodeURIComponent(path)}`)) as SandboxPreview
    } catch (err: unknown) {
      error.value = autobotApiErrorMessage(err, i18n.global.t('settings.sandboxFiles.errors.previewFile'))
      logger.error('Preview file error:', err)
      return null
    }
  }

  const getTree = async (path?: string): Promise<void> => {
    error.value = null
    await wrap(async () => {
      try {
        const data: { tree?: SandboxTreeNode[] } = path
          ? await api.get(`${API}/tree?path=${encodeURIComponent(path)}`)
          : await api.get(`${API}/tree`)
        tree.value = data.tree ?? []
      } catch (err: unknown) {
        error.value = autobotApiErrorMessage(err, i18n.global.t('settings.sandboxFiles.errors.loadTree'))
        logger.error('Get tree error:', err)
      }
    })
  }

  const getStats = async (): Promise<void> => {
    error.value = null
    await wrap(async () => {
      try {
        const data: SandboxStats = await api.get(`${API}/stats`)
        stats.value = data
      } catch (err: unknown) {
        error.value = autobotApiErrorMessage(err, i18n.global.t('settings.sandboxFiles.errors.loadStats'))
        logger.error('Get stats error:', err)
      }
    })
  }

  const renameItem = async (path: string, newName: string): Promise<boolean> => {
    error.value = null
    return wrap(async () => {
      try {
        const formData = new FormData()
        formData.append('path', path)
        formData.append('new_name', newName)
        await api.post(`${API}/rename`, formData)
        await getTree()
        return true
      } catch (err: unknown) {
        error.value = autobotApiErrorMessage(err, i18n.global.t('settings.sandboxFiles.errors.rename'))
        logger.error('Rename error:', err)
        return false
      }
    })
  }

  const deleteItem = async (path: string): Promise<boolean> => {
    error.value = null
    return wrap(async () => {
      try {
        await api.delete(`${API}/delete?path=${encodeURIComponent(path)}`)
        await getTree()
        return true
      } catch (err: unknown) {
        error.value = autobotApiErrorMessage(err, i18n.global.t('settings.sandboxFiles.errors.delete'))
        logger.error('Delete error:', err)
        return false
      }
    })
  }

  const createDirectory = async (path: string, name: string): Promise<boolean> => {
    error.value = null
    return wrap(async () => {
      try {
        const formData = new FormData()
        formData.append('path', path)
        formData.append('name', name)
        await api.post(`${API}/create_directory`, formData)
        await getTree()
        return true
      } catch (err: unknown) {
        error.value = autobotApiErrorMessage(err, i18n.global.t('settings.sandboxFiles.errors.createDirectory'))
        logger.error('Create directory error:', err)
        return false
      }
    })
  }

  const clearError = (): void => { error.value = null }

  return {
    // State
    tree,
    stats,
    loading,
    error,

    // Read methods
    viewFile,
    previewFile,
    getTree,
    getStats,

    // Write methods
    renameItem,
    deleteItem,
    createDirectory,

    // Utilities
    clearError,
  }
}
