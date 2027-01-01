<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss | Author: mrveiss -->
<template>
  <BaseModal
    :model-value="open"
    :title="t('canvasExport.title')"
    size="sm"
    sheet
    :close-label="t('ui.modal.closeDialog')"
    data-testid="canvas-export-modal"
    @close="$emit('close')"
  >
    <!-- Format selection -->
    <fieldset class="mb-4">
      <legend class="text-sm font-medium text-autobot-text-secondary mb-2">{{ t('canvasExport.format') }}</legend>
      <div class="grid grid-cols-2 gap-2">
        <label
          v-for="fmt in formats"
          :key="fmt.id"
          :class="[
            'flex items-center gap-2 p-3 rounded border cursor-pointer transition-colors',
            selectedFormat === fmt.id
              ? 'border-autobot-primary bg-autobot-primary/5'
              : 'border-autobot-border hover:bg-autobot-bg-hover',
          ]"
        >
          <input
            type="radio"
            :value="fmt.id"
            v-model="selectedFormat"
            class="sr-only"
          />
          <span class="text-xl" aria-hidden="true">{{ fmt.icon }}</span>
          <span class="text-sm font-medium">{{ fmt.label }}</span>
        </label>
      </div>
    </fieldset>

    <!-- Cell type toggles -->
    <fieldset class="mb-6">
      <legend class="text-sm font-medium text-autobot-text-secondary mb-2">{{ t('canvasExport.includeCellTypes') }}</legend>
      <div class="space-y-2">
        <label
          v-for="toggle in cellTypeToggles"
          :key="toggle.id"
          class="flex items-center gap-3 cursor-pointer"
        >
          <input
            type="checkbox"
            :value="toggle.id"
            v-model="includedTypes"
            class="rounded border-autobot-border"
          />
          <span class="text-sm">{{ toggle.label }}</span>
        </label>
      </div>
    </fieldset>

    <div class="flex gap-3">
      <button
        class="flex-1 px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded hover:opacity-90 font-medium"
        :aria-label="t('common.export')"
        @click="doExport"
      >
        {{ t('common.export') }}
      </button>
      <button
        class="px-4 py-2 border border-autobot-border rounded hover:bg-autobot-bg-hover"
        :aria-label="t('common.cancel')"
        @click="$emit('close')"
      >
        {{ t('common.cancel') }}
      </button>
    </div>
  </BaseModal>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseModal } from '@autobot/ui'

const { t } = useI18n()
defineProps<{ open: boolean }>()
const emit = defineEmits<{
  close: []
  export: [format: string, includedTypes: string[]]
}>()

const formats = computed(() => [
  { id: 'markdown', label: t('canvasExport.formats.markdown'), icon: '📝' },
  { id: 'pdf', label: t('canvasExport.formats.pdf'), icon: '📄' },
  { id: 'html', label: t('canvasExport.formats.html'), icon: '🌐' },
  { id: 'json', label: t('canvasExport.formats.json'), icon: '{ }' },
])

const cellTypeToggles = computed(() => [
  { id: 'markdown', label: t('canvasExport.markdownCells') },
  { id: 'chart', label: t('canvasExport.chartCells') },
  { id: 'code', label: t('canvasExport.codeCells') },
])

const selectedFormat = ref('markdown')
const includedTypes = ref(['markdown', 'chart', 'code'])

function doExport() {
  emit('export', selectedFormat.value, [...includedTypes.value])
  emit('close')
}
</script>
