// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert, formatFileSize, BaseSpinner, Icon, type IconName, EmptyState } from '@autobot/ui'
/**
 * FileBrowserTool - File Browser Interface
 *
 * Browse and manage files on the backend server.
 * Migrated from main AutoBot frontend - Issue #729.
 */

import { ref, computed, onMounted } from 'vue'
import { useAutobotApi } from '@/composables/useAutobotApi'
import { useAdminFileRoots } from '@/composables/useAdminFileRoots'
import { useI18n } from 'vue-i18n'
import { downloadAdminFile, downloadErrorKey } from '@/composables/adminFileDownload'
import { formatFleetDateTime } from '@/composables/useTimezone'

const api = useAutobotApi()
const { listFileRoots } = useAdminFileRoots()
const { t } = useI18n()

// State
const loading = ref(false)
const error = ref<string | null>(null)
const currentPath = ref('')
const pathInput = ref('')

interface FileEntry {
  name: string
  type: 'file' | 'directory'
  size: number
  modified: string
  permissions: string
}

const files = ref<FileEntry[]>([])
const selectedFile = ref<FileEntry | null>(null)
const fileContent = ref<string>('')
const showEditor = ref(false)

// Breadcrumb navigation
const breadcrumbs = computed(() => {
  const parts = currentPath.value.split('/').filter(Boolean)
  const crumbs = [{ name: 'root', path: '/' }]
  let path = ''
  for (const part of parts) {
    path += '/' + part
    crumbs.push({ name: part, path })
  }
  return crumbs
})

// Format file size
const SIZE_OPTIONS = { decimals: 2, units: ['B', 'KB', 'MB', 'GB', 'TB'] } as const

// Get file icon
function getFileIcon(entry: FileEntry): IconName {
  if (entry.type === 'directory') {
    return 'folder'
  }
  const ext = entry.name.split('.').pop()?.toLowerCase()
  if (['py', 'js', 'ts', 'vue', 'html', 'css'].includes(ext || '')) {
    return 'code'
  }
  if (['json', 'yaml', 'yml', 'toml', 'ini', 'conf'].includes(ext || '')) {
    return 'book'
  }
  if (['jpg', 'jpeg', 'png', 'gif', 'svg', 'webp'].includes(ext || '')) {
    return 'image'
  }
  return 'file'
}

async function loadDirectory(path: string): Promise<void> {
  loading.value = true
  error.value = null

  try {
    const filesList = await api.listFiles(path)
    files.value = (filesList || []) as FileEntry[]
    currentPath.value = path
    pathInput.value = path
    selectedFile.value = null
    showEditor.value = false
  } catch (e) {
    error.value = e instanceof Error ? e.message : 'Failed to load directory'
  } finally {
    loading.value = false
  }
}

async function openEntry(entry: FileEntry): Promise<void> {
  if (entry.type === 'directory') {
    const newPath = currentPath.value === '/'
      ? `/${entry.name}`
      : `${currentPath.value}/${entry.name}`
    await loadDirectory(newPath)
  } else {
    // Open file
    selectedFile.value = entry
    await loadFileContent(entry)
  }
}

async function loadFileContent(entry: FileEntry): Promise<void> {
  loading.value = true
  try {
    const filePath = currentPath.value === '/'
      ? `/${entry.name}`
      : `${currentPath.value}/${entry.name}`
    const content = await api.readFile(filePath)
    fileContent.value = content || ''
    showEditor.value = true
  } catch (e) {
    error.value = e instanceof Error ? e.message : 'Failed to load file'
  } finally {
    loading.value = false
  }
}

function goUp(): void {
  if (currentPath.value === '/') return
  const parts = currentPath.value.split('/').filter(Boolean)
  parts.pop()
  const newPath = '/' + parts.join('/')
  loadDirectory(newPath || '/')
}

function navigateTo(path: string): void {
  loadDirectory(path)
}

function goToPath(): void {
  if (pathInput.value) {
    loadDirectory(pathInput.value)
  }
}

async function downloadFile(entry: FileEntry): Promise<void> {
  try {
    const filePath = currentPath.value === '/'
      ? `/${entry.name}`
      : `${currentPath.value}/${entry.name}`
    await downloadAdminFile(filePath, entry.name)
  } catch (e) {
    const key = downloadErrorKey(e)
    error.value = key ? t(key) : e instanceof Error ? e.message : t('tools.admin.fileBrowserTool.downloadFailed')
  }
}

function closeEditor(): void {
  showEditor.value = false
  selectedFile.value = null
  fileContent.value = ''
}

// With no directory loaded yet there is nothing to reload: ask for the roots again.
async function refresh(): Promise<void> {
  if (currentPath.value) {
    await loadDirectory(currentPath.value)
    return
  }
  error.value = null
  try {
    const [start] = await listFileRoots()
    await loadDirectory(start)
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('tools.admin.fileBrowserTool.rootsFailed')
  }
}

onMounted(refresh)
</script>

<template>
  <div class="p-6 h-full flex flex-col">
    <div class="flex gap-6 flex-1 overflow-hidden">
      <!-- File Browser Panel -->
      <div class="flex-1 bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border flex flex-col overflow-hidden">
        <!-- Toolbar -->
        <div class="bg-autobot-bg-secondary border-b border-autobot-border px-4 py-3 flex items-center gap-4">
          <!-- Navigation buttons -->
          <button
            @click="goUp"
            :disabled="currentPath === '/'"
            class="p-2 text-autobot-text-secondary hover:text-autobot-text-primary hover:bg-autobot-bg-active rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex"
            :title="$t('tools.admin.fileBrowserTool.goUp')"
          >
            <Icon name="arrow-up" />
          </button>

          <!-- Path Input -->
          <div class="flex-1 flex items-center gap-2">
            <input
              v-model="pathInput"
              @keydown.enter="goToPath"
              type="text"
              class="flex-1 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary text-sm font-mono"
              :placeholder="$t('tools.admin.fileBrowserTool.pathToDirectory')"
            />
            <button
              @click="goToPath"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors text-sm"
            >
              {{ $t('tools.admin.fileBrowserTool.go') }}
            </button>
          </div>

          <!-- Refresh -->
          <button
            @click="refresh"
            :disabled="loading"
            class="p-2 text-autobot-text-secondary hover:text-autobot-text-primary hover:bg-autobot-bg-active rounded-lg transition-colors flex"
            :title="$t('tools.admin.fileBrowserTool.refresh')"
          >
            <Icon name="refresh" :spin="loading" />
          </button>
        </div>

        <!-- Breadcrumbs -->
        <div class="bg-autobot-bg-secondary border-b border-autobot-border px-4 py-2 flex items-center gap-1 text-sm overflow-x-auto">
          <button
            v-for="(crumb, index) in breadcrumbs"
            :key="crumb.path"
            @click="navigateTo(crumb.path)"
            class="flex items-center gap-1 hover:text-autobot-primary transition-colors"
          >
            <span v-if="index > 0" class="text-autobot-text-tertiary">/</span>
            <span :class="index === breadcrumbs.length - 1 ? 'font-medium text-autobot-primary' : 'text-autobot-text-secondary'">
              {{ crumb.name }}
            </span>
          </button>
        </div>

        <!-- Error Message -->
        <BaseAlert v-if="error" variant="error" class="m-4" :message="error" />

        <!-- Loading -->
        <div v-if="loading && !files.length" class="flex-1 flex items-center justify-center">
          <BaseSpinner size="lg" class="text-autobot-primary" :label="$t('settings.admin.configDefaultsSettings.loading')" />
        </div>

        <!-- File List -->
        <div v-else class="flex-1 overflow-auto">
          <table class="w-full">
            <thead class="bg-autobot-bg-secondary sticky top-0">
              <tr>
                <th class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider">{{ $t('tools.admin.fileBrowserTool.name') }}</th>
                <th class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider">{{ $t('tools.admin.fileBrowserTool.size') }}</th>
                <th class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider">{{ $t('tools.admin.fileBrowserTool.modified') }}</th>
                <th class="px-4 py-3 text-left text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider">{{ $t('tools.admin.fileBrowserTool.permissions') }}</th>
                <th class="px-4 py-3 text-right text-xs font-medium text-autobot-text-tertiary uppercase tracking-wider">{{ $t('tools.admin.fileBrowserTool.actions') }}</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-autobot-border">
              <tr
                v-for="entry in files"
                :key="entry.name"
                @dblclick="openEntry(entry)"
                :class="[
                  'hover:bg-autobot-bg-hover cursor-pointer transition-colors',
                  selectedFile?.name === entry.name ? 'bg-autobot-primary-bg' : ''
                ]"
              >
                <td class="px-4 py-3 whitespace-nowrap">
                  <div class="flex items-center gap-3">
                    <Icon :name="getFileIcon(entry)" :class="entry.type === 'directory' ? 'text-autobot-warning' : 'text-autobot-text-tertiary'" />
                    <span class="text-sm font-medium text-autobot-text-primary">{{ entry.name }}</span>
                  </div>
                </td>
                <td class="px-4 py-3 whitespace-nowrap text-sm text-autobot-text-tertiary">
                  {{ entry.type === 'directory' ? '-' : formatFileSize(entry.size, SIZE_OPTIONS) }}
                </td>
                <td class="px-4 py-3 whitespace-nowrap text-sm text-autobot-text-tertiary">
                  {{ formatFleetDateTime(entry.modified) }}
                </td>
                <td class="px-4 py-3 whitespace-nowrap text-sm text-autobot-text-tertiary font-mono">
                  {{ entry.permissions }}
                </td>
                <td class="px-4 py-3 whitespace-nowrap text-right">
                  <div class="flex items-center justify-end gap-2">
                    <button
                      v-if="entry.type === 'file'"
                      @click.stop="downloadFile(entry)"
                      class="p-1.5 text-autobot-text-tertiary hover:text-autobot-text-secondary transition-colors flex"
                      :title="$t('tools.admin.fileBrowserTool.download')"
                    >
                      <Icon name="download" size="sm" />
                    </button>
                    <button
                      @click.stop="openEntry(entry)"
                      class="p-1.5 text-autobot-text-tertiary hover:text-autobot-text-secondary transition-colors flex"
                      :title="entry.type === 'directory' ? 'Open' : 'View'"
                    >
                      <Icon name="eye" size="sm" />
                    </button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>

          <EmptyState v-if="files.length === 0 && !loading">
            <template #icon><Icon name="folder" size="2xl" /></template>
            <template #description>
              {{ $t('tools.admin.fileBrowserTool.emptyDirectory') }}
            </template>
          </EmptyState>
        </div>
      </div>

      <!-- File Viewer/Editor Panel -->
      <div v-if="showEditor" class="w-1/2 bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border flex flex-col overflow-hidden">
        <!-- Header -->
        <div class="bg-autobot-bg-secondary border-b border-autobot-border px-4 py-3 flex items-center justify-between">
          <div class="flex items-center gap-2">
            <Icon name="file" class="text-autobot-text-tertiary" />
            <span class="font-medium text-autobot-text-primary">{{ selectedFile?.name }}</span>
          </div>
          <button
            @click="closeEditor"
            :title="$t('deploymentLogViewer.close')"
            class="p-1.5 text-autobot-text-tertiary hover:text-autobot-text-secondary transition-colors flex"
          >
            <Icon name="times" />
          </button>
        </div>

        <!-- Content -->
        <div class="flex-1 overflow-auto">
          <pre class="p-4 text-sm font-mono text-autobot-text-primary whitespace-pre-wrap">{{ fileContent }}</pre>
        </div>
      </div>
    </div>
  </div>
</template>
