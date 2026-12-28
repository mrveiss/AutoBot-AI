<template>
  <BaseModal
    :model-value="open"
    :title="$t('views.plugins.install.title')"
    :close-label="$t('common.close')"
    :width="520"
    @close="onClose"
  >
    <div ref="pluginTablistRef" class="modal-tabs" role="tablist">
      <button
        v-bind="tabAttrs('zip')"
        class="modal-tab"
        :class="{ active: activeTab === 'zip' }"
        @click="activeTab = 'zip'"
        @keydown="handleTabKeydown"
      >
        {{ $t('views.plugins.install.zipTab') }}
      </button>
      <button
        v-bind="tabAttrs('git')"
        class="modal-tab"
        :class="{ active: activeTab === 'git' }"
        @click="activeTab = 'git'"
        @keydown="handleTabKeydown"
      >
        {{ $t('views.plugins.install.gitTab') }}
      </button>
    </div>

    <div class="modal-body">
      <!-- ZIP tab -->
      <div v-if="activeTab === 'zip'" v-bind="panelAttrs('zip')" class="tab-pane">
        <p class="hint">{{ $t('views.plugins.install.zipHint') }}</p>
        <BaseDropZone
          :title="zipFile?.name ?? $t('views.plugins.install.zipPickFile')"
          :browse-label="$t('ui.fileDrop.browseOne')"
          accept=".zip"
          :multiple="false"
          :disabled="busy"
          :refusal-text="refusalText"
          data-testid="plugin-zip"
          @files="takeZip($event[0])"
          @refused="error = refusalText($event[0])"
        >
          <template #icon><Icon :name="zipFile ? 'file' : 'cloud-upload-alt'" /></template>
        </BaseDropZone>
      </div>

      <!-- Git tab -->
      <div v-if="activeTab === 'git'" v-bind="panelAttrs('git')" class="tab-pane">
        <p class="hint">{{ $t('views.plugins.install.gitHint') }}</p>
        <label class="form-field">
          <span class="form-label">{{ $t('views.plugins.install.gitUrlLabel') }}</span>
          <input
            v-model.trim="gitUrl"
            type="url"
            class="form-input"
            placeholder="https://github.com/owner/repo.git"
            autocomplete="off"
            spellcheck="false"
          />
        </label>
        <label class="form-field">
          <span class="form-label">
            {{ $t('views.plugins.install.gitRefLabel') }}
            <span class="form-label-optional">{{ $t('common.optional') }}</span>
          </span>
          <input
            v-model.trim="gitRef"
            type="text"
            class="form-input"
            placeholder="main"
            autocomplete="off"
            spellcheck="false"
          />
        </label>
      </div>

      <div v-if="error" class="error-banner" role="alert">
        {{ error }}
      </div>
      <div v-if="successMessage" class="success-banner" role="status">
        {{ successMessage }}
      </div>
    </div>

    <template #actions>
      <BaseButton variant="ghost" :disabled="busy" @click="onClose">
        {{ $t('common.cancel') }}
      </BaseButton>
      <BaseButton :disabled="!canSubmit || busy" @click="submit">
        {{ busy ? $t('views.plugins.install.installing') : $t('views.plugins.install.install') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton, BaseDropZone, BaseModal } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { useFileRefusalText } from '@/composables/useFileRefusalText'
import { usePlugins } from '@/composables/usePlugins'
import { useTabs } from '@/composables/useTabs'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{
  (e: 'close'): void
  (e: 'installed', payload: { name: string; version: string }): void
}>()

const { t } = useI18n()
const { installFromZip, installFromGit, error: composableError } = usePlugins()
const refusalText = useFileRefusalText(() => t('views.plugins.install.zipOnly'))
let closeTimer: ReturnType<typeof setTimeout> | null = null

const PLUGIN_TAB_IDS = ['zip', 'git'] as const
const { activeTab, tabAttrs, panelAttrs, handleKeydown: handleTabKeydown, tablistRef: pluginTablistRef } =
  useTabs(PLUGIN_TAB_IDS)
const zipFile = ref<File | null>(null)
const gitUrl = ref('')
const gitRef = ref('')
const busy = ref(false)
const error = ref<string | null>(null)
const successMessage = ref<string | null>(null)

const canSubmit = computed(() => {
  if (activeTab.value === 'zip') return zipFile.value !== null
  return gitUrl.value.length > 0
})

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      activeTab.value = 'zip'
      zipFile.value = null
      gitUrl.value = ''
      gitRef.value = ''
      error.value = null
      successMessage.value = null
      busy.value = false
    }
  },
)

function takeZip(file: File) {
  zipFile.value = file
  error.value = null
}

function onClose() {
  if (busy.value) return
  emit('close')
}

async function submit() {
  if (!canSubmit.value || busy.value) return
  busy.value = true
  error.value = null
  successMessage.value = null
  try {
    const result =
      activeTab.value === 'zip' && zipFile.value
        ? await installFromZip(zipFile.value)
        : await installFromGit(gitUrl.value, gitRef.value || undefined)
    if (result) {
      successMessage.value = `${result.name} v${result.version}`
      emit('installed', result)
      closeTimer = setTimeout(() => emit('close'), 800)
    } else {
      error.value = composableError.value || t('views.plugins.install.failed')
    }
  } finally {
    busy.value = false
  }
}

onUnmounted(() => {
  if (closeTimer) {
    clearTimeout(closeTimer)
    closeTimer = null
  }
})
</script>

<style scoped>
/* #10882: overlay/header/footer chrome now provided by @autobot/ui BaseModal;
   the install tabs + form body remain here. */
.modal-tabs {
  display: flex;
  border-bottom: 1px solid var(--border-default);
  margin-bottom: var(--spacing-md);
}

.modal-tab {
  background: transparent;
  border: none;
  border-bottom: 2px solid transparent;
  color: var(--text-secondary);
  padding: var(--spacing-sm) var(--spacing-md);
  font-size: var(--text-sm);
  font-weight: 500;
  cursor: pointer;
  transition: color var(--duration-150), border-color var(--duration-150);
}

.modal-tab.active {
  color: var(--info-fg);
  border-bottom-color: var(--color-info);
}

.modal-body {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-md);
}

.hint {
  margin: 0;
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-xs);
}

.form-label {
  font-size: var(--text-sm);
  font-weight: 500;
  color: var(--text-primary);
  display: flex;
  gap: var(--spacing-xs);
  align-items: baseline;
}

.form-label-optional {
  font-size: var(--text-xs);
  color: var(--text-tertiary);
  font-weight: 400;
}

.form-input {
  background: var(--bg-tertiary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  padding: var(--spacing-sm) var(--spacing-md);
  font-size: var(--text-sm);
  color: var(--text-primary);
  font-family: var(--font-mono);
}

.form-input:focus {
  outline: none;
  border-color: var(--color-info);
}

.error-banner {
  background: var(--color-error-bg);
  border: 1px solid var(--color-error-border);
  color: var(--alert-text);
  padding: var(--spacing-sm) var(--spacing-md);
  border-radius: var(--radius-md);
  font-size: var(--text-sm);
}

.success-banner {
  background: var(--color-success-bg);
  border: 1px solid var(--color-success-border);
  color: var(--ok-fg);
  padding: var(--spacing-sm) var(--spacing-md);
  border-radius: var(--radius-md);
  font-size: var(--text-sm);
}
</style>
