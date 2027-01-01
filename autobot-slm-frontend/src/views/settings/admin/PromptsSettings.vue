// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert, BaseButton, BaseSpinner, Icon, EmptyState } from '@autobot/ui'
/**
 * PromptsSettings - Prompt Template Management
 *
 * Migrated from main AutoBot frontend for Issue #729.
 * Provides management of system prompts for LLM interactions.
 */

import { ref, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useAutobotApi, type PromptTemplate } from '@/composables/useAutobotApi'
import { formatFleetDateTime } from '@/composables/useTimezone'

const { t } = useI18n()
const api = useAutobotApi()

// State
const loading = ref(false)
const saving = ref(false)
const error = ref<string | null>(null)
const success = ref<string | null>(null)

// Prompts data
const prompts = ref<PromptTemplate[]>([])
const selectedPrompt = ref<PromptTemplate | null>(null)
const editedContent = ref('')
const searchQuery = ref('')

// Category filter
const selectedCategory = ref<string | null>(null)

// Computed
const categories = computed(() => {
  const cats = new Set(prompts.value.map(p => p.category))
  return Array.from(cats).sort()
})

const filteredPrompts = computed(() => {
  let filtered = prompts.value

  if (searchQuery.value) {
    const query = searchQuery.value.toLowerCase()
    filtered = filtered.filter(p =>
      p.name.toLowerCase().includes(query) ||
      p.content.toLowerCase().includes(query)
    )
  }

  if (selectedCategory.value) {
    filtered = filtered.filter(p => p.category === selectedCategory.value)
  }

  return filtered
})

const hasUnsavedChanges = computed(() => {
  if (!selectedPrompt.value) return false
  return editedContent.value !== selectedPrompt.value.content
})

// Methods
async function loadPrompts(): Promise<void> {
  loading.value = true
  error.value = null

  try {
    prompts.value = await api.getPromptTemplates()
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.admin.promptsSettings.failedToLoadPrompts')
  } finally {
    loading.value = false
  }
}

function selectPrompt(prompt: PromptTemplate): void {
  if (hasUnsavedChanges.value) {
    if (!confirm(t('settings.admin.promptsSettings.youHaveUnsavedChangesDiscardThem'))) {
      return
    }
  }
  selectedPrompt.value = prompt
  editedContent.value = prompt.content
}

function clearSelection(): void {
  selectedPrompt.value = null
  editedContent.value = ''
}

async function savePrompt(): Promise<void> {
  if (!selectedPrompt.value) return

  saving.value = true
  error.value = null

  try {
    await api.updatePromptTemplate(selectedPrompt.value.id, {
      content: editedContent.value,
    })

    // Update local data
    const index = prompts.value.findIndex(p => p.id === selectedPrompt.value?.id)
    if (index !== -1) {
      prompts.value[index] = {
        ...prompts.value[index],
        content: editedContent.value,
        modified_at: new Date().toISOString(),
      }
    }

    selectedPrompt.value.content = editedContent.value

    success.value = t('settings.admin.promptsSettings.promptSaved')
    setTimeout(() => { success.value = null }, 3000)
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.admin.promptsSettings.failedToSavePrompt')
  } finally {
    saving.value = false
  }
}

async function revertToDefault(): Promise<void> {
  if (!selectedPrompt.value) return

  if (!confirm(t('settings.admin.promptsSettings.areYouSureYouWantToRevert'))) {
    return
  }

  saving.value = true
  error.value = null

  try {
    await api.revertPromptToDefault(selectedPrompt.value.id)
    success.value = t('settings.admin.promptsSettings.promptReverted')

    // Reload prompts to get the default content
    await loadPrompts()

    // Re-select the prompt if it still exists
    const prompt = prompts.value.find(p => p.id === selectedPrompt.value?.id)
    if (prompt) {
      selectedPrompt.value = prompt
      editedContent.value = prompt.content
    } else {
      clearSelection()
    }

    setTimeout(() => { success.value = null }, 3000)
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.admin.promptsSettings.failedToRevertPrompt')
  } finally {
    saving.value = false
  }
}

// Initialize
onMounted(() => {
  loadPrompts()
})
</script>

<template>
  <div class="p-6 space-y-6">
    <!-- Messages -->
    <BaseAlert v-if="error" variant="error" :message="error" dismissible :dismiss-label="$t('settings.admin.promptsSettings.dismissError')" @dismiss="error = null" />

    <BaseAlert v-if="success" variant="success" :message="success" />

    <!-- Header with Controls -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
      <div class="flex items-center justify-between mb-4">
        <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.admin.promptsSettings.promptTemplates') }}</h2>
        <button
          @click="loadPrompts"
          :disabled="loading"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 flex items-center gap-2"
        >
          <BaseSpinner v-if="loading" size="sm" />
          <Icon v-else name="refresh" size="sm" />
          {{ $t('settings.admin.promptsSettings.reloadPrompts') }}
        </button>
      </div>

      <!-- Filters -->
      <div class="flex flex-col sm:flex-row gap-4">
        <div class="flex-1">
          <div class="relative">
            <Icon name="search" class="absolute left-3 top-1/2 -translate-y-1/2 text-autobot-text-tertiary" />
            <input
              v-model="searchQuery"
              type="text"
              :placeholder="$t('settings.admin.promptsSettings.searchPrompts')"
              class="w-full pl-10 pr-4 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            />
          </div>
        </div>
        <div class="sm:w-48">
          <select
            v-model="selectedCategory"
            class="w-full px-4 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
          >
            <option :value="null">{{ $t('settings.admin.promptsSettings.allCategories') }}</option>
            <option v-for="cat in categories" :key="cat" :value="cat">
              {{ cat }}
            </option>
          </select>
        </div>
      </div>
    </div>

    <div class="grid lg:grid-cols-2 gap-6">
      <!-- Prompts List -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border overflow-hidden">
        <div class="p-4 bg-autobot-bg-secondary border-b border-autobot-border">
          <h3 class="font-medium text-autobot-text-primary">{{ $t('settings.admin.promptsSettings.availablePromptsCount', { count: filteredPrompts.length }) }}</h3>
        </div>

        <!-- Loading -->
        <div v-if="loading" class="flex items-center justify-center py-12">
          <BaseSpinner size="lg" class="text-autobot-primary" :label="$t('settings.admin.configDefaultsSettings.loading')" />
        </div>

        <!-- Empty State -->
        <EmptyState v-else-if="filteredPrompts.length === 0">
          <template #icon><Icon name="file-alt" size="2xl" /></template>
          <template #description>
            {{ prompts.length === 0 ? $t('settings.admin.promptsSettings.noPromptsAvailable') : $t('settings.admin.promptsSettings.noPromptsMatchYourSearch') }}
          </template>
        </EmptyState>

        <!-- Prompts -->
        <div v-else class="divide-y divide-autobot-border-subtle max-h-[500px] overflow-y-auto">
          <button
            v-for="prompt in filteredPrompts"
            :key="prompt.id"
            @click="selectPrompt(prompt)"
            :class="[
              'w-full text-left p-4 hover:bg-autobot-bg-hover transition-colors',
              selectedPrompt?.id === prompt.id ? 'bg-autobot-primary-bg border-l-4 border-autobot-primary' : '',
            ]"
          >
            <div class="flex items-start justify-between gap-3">
              <div class="flex-1 min-w-0">
                <h4 class="font-medium text-autobot-text-primary truncate">{{ prompt.name }}</h4>
                <p class="text-sm text-autobot-text-tertiary mt-1 line-clamp-2">
                  {{ prompt.content.substring(0, 100) }}{{ prompt.content.length > 100 ? '...' : '' }}
                </p>
                <div class="flex items-center gap-2 mt-2">
                  <span class="px-2 py-0.5 bg-autobot-pill-idle-bg text-autobot-pill-idle-fg rounded-sm text-xs">
                    {{ prompt.category }}
                  </span>
                  <span v-if="prompt.is_default" class="px-2 py-0.5 bg-autobot-illus-1-tint text-autobot-text-primary rounded-sm text-xs">
                    {{ $t('settings.admin.promptsSettings.default') }}
                  </span>
                </div>
              </div>
              <Icon name="chevron-right" class="text-autobot-text-tertiary shrink-0" />
            </div>
          </button>
        </div>
      </div>

      <!-- Prompt Editor -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border overflow-hidden">
        <div class="p-4 bg-autobot-bg-secondary border-b border-autobot-border flex items-center justify-between">
          <h3 class="font-medium text-autobot-text-primary">
            {{ selectedPrompt ? $t('settings.admin.promptsSettings.editing', { name: selectedPrompt.name }) : $t('settings.admin.promptsSettings.selectAPrompt') }}
          </h3>
          <div v-if="hasUnsavedChanges" class="px-2 py-0.5 bg-autobot-pill-warn-bg text-autobot-pill-warn-fg rounded-sm text-xs font-medium">
            {{ $t('settings.admin.promptsSettings.unsavedChanges') }}
          </div>
        </div>

        <EmptyState v-if="!selectedPrompt">
          <template #icon><Icon name="edit" size="2xl" /></template>
          <template #description>
            {{ $t('settings.admin.promptsSettings.selectAPromptFrom') }}
          </template>
        </EmptyState>

        <div v-else class="p-4">
          <!-- Prompt Info -->
          <div class="mb-4 p-3 bg-autobot-bg-secondary rounded-lg">
            <div class="grid grid-cols-2 gap-4 text-sm">
              <div>
                <span class="text-autobot-text-tertiary">{{ $t('settings.admin.promptsSettings.category') }}</span>
                <span class="ml-2 font-medium text-autobot-text-primary">{{ selectedPrompt.category }}</span>
              </div>
              <div>
                <span class="text-autobot-text-tertiary">{{ $t('settings.admin.promptsSettings.status') }}</span>
                <span :class="[
                  'ml-2 font-medium',
                  selectedPrompt.is_default ? 'text-autobot-text-link' : 'text-autobot-text-primary',
                ]">
                  {{ selectedPrompt.is_default ? $t('settings.admin.promptsSettings.default') : $t('settings.admin.promptsSettings.custom') }}
                </span>
              </div>
              <div class="col-span-2">
                <span class="text-autobot-text-tertiary">{{ $t('settings.admin.promptsSettings.lastModified') }}</span>
                <span class="ml-2 font-medium text-autobot-text-primary">
                  {{ formatFleetDateTime(selectedPrompt.modified_at ?? null) }}
                </span>
              </div>
            </div>
          </div>

          <!-- Editor -->
          <div class="mb-4">
            <label class="block text-sm font-medium text-autobot-text-secondary mb-2">{{ $t('settings.admin.promptsSettings.promptContent') }}</label>
            <textarea
              v-model="editedContent"
              rows="12"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary font-mono text-sm resize-y"
              :placeholder="$t('settings.admin.promptsSettings.enterPromptContent')"
            ></textarea>
          </div>

          <!-- Actions -->
          <div class="flex flex-wrap gap-3">
            <BaseButton :disabled="saving || !hasUnsavedChanges" :loading="saving" @click="savePrompt">
              <template #icon-left>
                <Icon name="check" size="sm" />
              </template>
              {{ $t('settings.admin.promptsSettings.saveChanges') }}
            </BaseButton>

            <button
              @click="revertToDefault"
              :disabled="saving || selectedPrompt.is_default"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary hover:bg-autobot-primary-hover rounded-lg disabled:opacity-50 flex items-center gap-2"
            >
              <Icon name="undo" size="sm" />
              {{ $t('settings.admin.promptsSettings.revertToDefault') }}
            </button>

            <button
              @click="clearSelection"
              class="px-4 py-2 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active flex items-center gap-2"
            >
              <Icon name="times" size="sm" />
              {{ $t('settings.admin.promptsSettings.cancel') }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
