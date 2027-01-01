<!--
AutoBot - AI-Powered Automation Platform
Copyright (c) 2025 mrveiss
Author: mrveiss

MemoryPrivacyPanel.vue - Memory transparency, forget, and export controls
Issue #10554: Per-user memory transparency + edit/forget-everywhere + export
-->

<template>
  <div class="memory-privacy-panel">
    <div class="panel-header">
      <h3 class="panel-title">
        <Icon name="brain" aria-hidden="true" />
        {{ t('settings.memoryPrivacy.title') }}
      </h3>
      <p class="panel-desc">
        {{ t('settings.memoryPrivacy.description') }}
      </p>
    </div>

    <!-- Toolbar -->
    <div class="toolbar">
      <BaseButton :disabled="loading" @click="loadMemories">
        <Icon :name="loading ? 'sync-alt' : 'sync'" :spin="loading" aria-hidden="true" />
        {{ loading ? t('settings.memoryPrivacy.loading') : t('settings.memoryPrivacy.refresh') }}
      </BaseButton>
      <BaseButton variant="secondary" :disabled="exporting" @click="downloadExport">
        <Icon :name="exporting ? 'sync-alt' : 'download'" :spin="exporting" aria-hidden="true" />
        {{ exporting ? t('settings.memoryPrivacy.preparing') : t('settings.memoryPrivacy.exportJson') }}
      </BaseButton>
    </div>

    <!-- Summary bar -->
    <div v-if="memories.length > 0" class="summary-bar">
      <span class="total-badge">{{ t('settings.memoryPrivacy.itemCount', { count: memories.length }) }}</span>
      <span v-for="(count, store) in storeCounts" :key="store" class="store-badge">
        {{ store }}: {{ count }}
      </span>
    </div>

    <!-- Empty state -->
    <div v-if="!loading && memories.length === 0 && loaded" class="empty-state">
      <Icon name="check-circle" aria-hidden="true" />
      {{ t('settings.memoryPrivacy.emptyState') }}
    </div>

    <!-- Memory list -->
    <ul v-if="memories.length > 0" class="memory-list" :aria-label="t('settings.memoryPrivacy.listLabel')">
      <li
        v-for="item in memories"
        :key="keyOf(item)"
        class="memory-item"
        :class="{ 'is-deleting': deletingIds.has(item.memory_id) }"
      >
        <div class="item-header">
          <span class="store-tag" :data-store="item.store">{{ item.store }}</span>
          <span class="item-ts">{{ formatTs(item.timestamp) }}</span>
        </div>
        <template v-if="keyOf(item) in drafts">
          <BaseTextarea
            v-model="drafts[keyOf(item)]"
            :maxlength="AMEND_MAX_CHARS"
            :disabled="savingKeys.has(keyOf(item))"
            :aria-label="t('settings.memoryPrivacy.editAriaLabel', { store: item.store })"
          />
          <BaseAlert
            v-if="failedKeys.has(keyOf(item))"
            variant="error"
            size="compact"
            :message="t('settings.memoryPrivacy.amendFailed')"
          />
          <div class="item-actions">
            <BaseButton size="sm" data-testid="memory-save"
              :disabled="savingKeys.has(keyOf(item)) || !drafts[keyOf(item)].trim()"
              @click="saveEdit(item)"
            >
              {{ savingKeys.has(keyOf(item)) ? t('common.saving') : t('common.save') }}
            </BaseButton>
            <BaseButton variant="ghost" size="sm" data-testid="memory-cancel"
              :disabled="savingKeys.has(keyOf(item))"
              @click="closeEdit(item)"
            >
              {{ t('common.cancel') }}
            </BaseButton>
          </div>
        </template>
        <p v-else class="item-content">{{ item.content || t('settings.memoryPrivacy.noPreview') }}</p>
        <details v-if="item.provenance && Object.keys(item.provenance).length > 0" class="provenance">
          <summary>{{ t('settings.memoryPrivacy.provenance') }}</summary>
          <pre class="provenance-data">{{ JSON.stringify(item.provenance, null, 2) }}</pre>
        </details>
        <div class="item-actions">
          <BaseButton variant="secondary" size="sm" data-testid="memory-edit"
            v-if="typeof item.editable_content === 'string' && !(keyOf(item) in drafts)"
            :disabled="deletingIds.has(item.memory_id)"
            @click="startEdit(item)"
            :aria-label="t('settings.memoryPrivacy.editAriaLabel', { store: item.store })"
          >
            {{ t('common.edit') }}
          </BaseButton>
          <BaseButton variant="error" size="sm"
            :disabled="deletingIds.has(item.memory_id)"
            @click="forgetItem(item)"
            :aria-label="t('settings.memoryPrivacy.forgetAriaLabel', { store: item.store })"
          >
            <Icon name="trash" aria-hidden="true" />
            {{ t('settings.memoryPrivacy.forget') }}
          </BaseButton>
          <BaseButton variant="ghost" size="sm"
            :disabled="deletingIds.has(item.memory_id)"
            @click="forgetEverywhere(item)"
            :aria-label="t('settings.memoryPrivacy.forgetEverywhereAriaLabel', { id: item.memory_id })"
          >
            <Icon name="times-circle" aria-hidden="true" />
            {{ t('settings.memoryPrivacy.forgetEverywhere') }}
          </BaseButton>
        </div>
      </li>
    </ul>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { formatISOString } from '@/utils/formatHelpers'
import { useI18n } from 'vue-i18n'
import { isHttpError, BaseAlert, BaseButton, BaseTextarea, saveTextFile } from '@autobot/ui'
import type { paths } from '@/types/generated/api'
import { createLogger } from '@/utils/debugUtils'
import { useNotificationBus } from '@/composables/useNotificationBus'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import Icon from '@/components/ui/Icon.vue'
import apiClient from '@/utils/ApiClient'

const logger = createLogger('MemoryPrivacyPanel')
const { t } = useI18n()
const { showToast } = useNotificationBus()
const { confirm } = useConfirmDialog()

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

interface MemoryItem {
  memory_id: string
  store: string
  content: string
  provenance: Record<string, unknown>
  timestamp: string
  /** The full text, sent only where the server can amend it (verbatim and working memory). */
  editable_content?: string | null
}

type AmendBody =
  paths['/api/memory/privacy/{store}/{memory_id}']['put']['requestBody']['content']['application/json']

// Mirrors the server's AMEND_MAX_CHARS, and the length of the preview it lists.
const AMEND_MAX_CHARS = 8192
const PREVIEW_CHARS = 300

const memories = ref<MemoryItem[]>([])
const loading = ref(false)
const exporting = ref(false)
const loaded = ref(false)
const deletingIds = ref<Set<string>>(new Set())
// Edits in progress, held apart from the list so that a reload cannot drop typed text.
const drafts = ref<Record<string, string>>({})
const savingKeys = ref<Set<string>>(new Set())
const failedKeys = ref<Set<string>>(new Set())

// ---------------------------------------------------------------------------
// Computed
// ---------------------------------------------------------------------------

const storeCounts = computed(() => {
  const counts: Record<string, number> = {}
  for (const m of memories.value) {
    counts[m.store] = (counts[m.store] || 0) + 1
  }
  return counts
})

// ---------------------------------------------------------------------------
// Methods
// ---------------------------------------------------------------------------

const formatTs = formatISOString

const keyOf = (item: MemoryItem) => `${item.store}:${item.memory_id}`

function toggled(set: Set<string>, key: string, on: boolean): Set<string> {
  const next = new Set(set)
  if (on) next.add(key)
  else next.delete(key)
  return next
}

function startEdit(item: MemoryItem) {
  drafts.value[keyOf(item)] = item.editable_content ?? ''
}

function closeEdit(item: MemoryItem) {
  delete drafts.value[keyOf(item)]
  failedKeys.value = toggled(failedKeys.value, keyOf(item), false)
}

async function saveEdit(item: MemoryItem) {
  const key = keyOf(item)
  const body: AmendBody = { content: drafts.value[key] }
  savingKeys.value = toggled(savingKeys.value, key, true)
  failedKeys.value = toggled(failedKeys.value, key, false)
  try {
    await apiClient.put(`/api/memory/privacy/${item.store}/${encodeURIComponent(item.memory_id)}`, body)
    // A reload may have replaced the row while the save was in flight.
    memories.value = memories.value.map(m =>
      keyOf(m) === key
        ? { ...m, content: body.content.slice(0, PREVIEW_CHARS), editable_content: body.content }
        : m,
    )
    closeEdit(item)
    showToast(t('settings.memoryPrivacy.amended'), 'success')
  } catch (err) {
    logger.warn('MemoryPrivacyPanel: amend failed', err)
    failedKeys.value = toggled(failedKeys.value, key, true)
  } finally {
    savingKeys.value = toggled(savingKeys.value, key, false)
  }
}

/** Rows being edited stay, even when the reloaded list no longer has them. */
function withEditedRows(fetched: MemoryItem[]): MemoryItem[] {
  const listed = new Set(fetched.map(keyOf))
  const kept = memories.value.filter(m => keyOf(m) in drafts.value && !listed.has(keyOf(m)))
  return [...kept, ...fetched]
}

async function loadMemories() {
  loading.value = true
  loaded.value = false
  try {
    const data = await apiClient.get<{ memories: MemoryItem[] }>('/api/memory/privacy/list')
    memories.value = withEditedRows(data.memories || [])
    loaded.value = true
    logger.debug('MemoryPrivacyPanel: loaded %d items', memories.value.length)
  } catch (err) {
    logger.warn('MemoryPrivacyPanel: load failed', err)
    showToast(t('settings.memoryPrivacy.loadFailed'), 'error')
    loaded.value = true
  } finally {
    loading.value = false
  }
}

async function forgetItem(item: MemoryItem) {
  const ok = await confirm({
    title: t('settings.memoryPrivacy.forgetConfirmTitle'),
    message: t('settings.memoryPrivacy.forgetConfirmMessage', { store: item.store }),
  })
  if (!ok) return
  deletingIds.value = new Set([...deletingIds.value, item.memory_id])
  try {
    await apiClient.delete(`/api/memory/privacy/${item.store}/${encodeURIComponent(item.memory_id)}`)
    closeEdit(item)
    memories.value = memories.value.filter(m => m.memory_id !== item.memory_id)
    showToast(t('settings.memoryPrivacy.forgotten'), 'success')
    logger.info('MemoryPrivacyPanel: forgot %s from %s', item.memory_id, item.store)
  } catch (err) {
    logger.warn('MemoryPrivacyPanel: forget failed', err)
    showToast(t('settings.memoryPrivacy.forgetFailed'), 'error')
  } finally {
    const next = new Set(deletingIds.value)
    next.delete(item.memory_id)
    deletingIds.value = next
  }
}

async function forgetEverywhere(item: MemoryItem) {
  const ok = await confirm({
    title: t('settings.memoryPrivacy.forgetEverywhereConfirmTitle'),
    message: t('settings.memoryPrivacy.forgetEverywhereConfirmMessage'),
  })
  if (!ok) return
  deletingIds.value = new Set([...deletingIds.value, item.memory_id])
  try {
    const result = await apiClient.delete<{ deleted_from: string[] }>(
      `/api/memory/privacy/forget-everywhere/${encodeURIComponent(item.memory_id)}`
    )
    closeEdit(item)
    memories.value = memories.value.filter(m => m.memory_id !== item.memory_id)
    const from = (result.deleted_from || []).join(', ') || t('settings.memoryPrivacy.noStores')
    showToast(t('settings.memoryPrivacy.forgottenFrom', { stores: from }), 'success')
    logger.info('MemoryPrivacyPanel: forget-everywhere %s → %s', item.memory_id, from)
  } catch (err) {
    logger.warn('MemoryPrivacyPanel: forget-everywhere failed', err)
    // #13739: a 409 means this id exists in more than one store, so the backend
    // refuses to guess which one was meant rather than deleting both. The row's
    // own per-store delete is the way out, so say that instead of "failed".
    const ambiguous = isHttpError(err) && err.status === 409
    showToast(
      t(
        ambiguous
          ? 'settings.memoryPrivacy.forgetEverywhereAmbiguous'
          : 'settings.memoryPrivacy.forgetEverywhereFailed',
      ),
      'error',
    )
  } finally {
    const next = new Set(deletingIds.value)
    next.delete(item.memory_id)
    deletingIds.value = next
  }
}

async function downloadExport() {
  exporting.value = true
  try {
    // ApiClient.get returns parsed JSON directly — no axios envelope.
    const data = await apiClient.get<Record<string, unknown>>('/api/memory/privacy/export')
    saveTextFile(JSON.stringify(data, null, 2), 'memory_export.json', 'application/json')
    showToast(t('settings.memoryPrivacy.exportDownloaded'), 'success')
    logger.info('MemoryPrivacyPanel: export downloaded')
  } catch (err) {
    logger.warn('MemoryPrivacyPanel: export failed', err)
    showToast(t('settings.memoryPrivacy.exportFailed'), 'error')
  } finally {
    exporting.value = false
  }
}

// ---------------------------------------------------------------------------
// Lifecycle
// ---------------------------------------------------------------------------

onMounted(loadMemories)
</script>

<style scoped>
.memory-privacy-panel {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-md, 1rem);
}

.panel-header {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-xs, 0.25rem);
}

.panel-title {
  font-size: var(--text-base);
  font-weight: 600;
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin: 0;
}

.panel-desc {
  font-size: var(--text-sm);
  color: var(--text-secondary);
  margin: 0;
}

.toolbar {
  display: flex;
  gap: var(--spacing-sm, 0.5rem);
  flex-wrap: wrap;
}

.summary-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  font-size: 0.8rem;
}
.total-badge { font-weight: 600; color: var(--text-primary); }
.store-badge {
  padding: 0.15rem 0.5rem;
  background: var(--surface-secondary, var(--mempriv-surface-secondary));
  border-radius: 999px;
  color: var(--text-secondary);
}

.empty-state {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  color: var(--text-secondary);
  font-size: 0.9rem;
  padding: 1rem 0;
}

.memory-list {
  list-style: none;
  padding: 0;
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.memory-item {
  padding: 0.75rem 1rem;
  background: var(--surface-secondary, var(--mempriv-item-surface));
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  transition: opacity 0.2s;
}
.memory-item.is-deleting { opacity: 0.4; pointer-events: none; }

.item-header {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin-bottom: 0.4rem;
}

.store-tag {
  padding: 0.1rem 0.5rem;
  border-radius: 999px;
  font-size: var(--text-xs);
  font-weight: 600;
  text-transform: uppercase;
  background: var(--color-primary-muted, var(--mempriv-primary-muted));
  color: var(--color-primary);
}

.item-ts {
  font-size: var(--text-xs);
  color: var(--text-muted);
  margin-left: auto;
}

.item-content {
  font-size: var(--text-sm);
  color: var(--text-primary);
  margin: 0 0 0.5rem;
  word-break: break-word;
  white-space: pre-wrap;
  max-height: 6rem;
  overflow-y: auto;
}

.provenance { margin-bottom: 0.5rem; }
.provenance summary { font-size: 0.8rem; cursor: pointer; color: var(--text-secondary); }
.provenance-data {
  font-size: var(--text-xs);
  background: var(--surface-tertiary, var(--mempriv-surface-tertiary));
  padding: 0.5rem;
  border-radius: var(--radius-default);
  overflow-x: auto;
  margin-top: 0.25rem;
}

.item-actions {
  display: flex;
  gap: 0.4rem;
  flex-wrap: wrap;
}
</style>
