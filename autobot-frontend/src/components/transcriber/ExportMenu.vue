<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<script setup lang="ts">
import { BaseButton, BaseDropdownMenu, httpErrorFrom, saveBlob } from '@autobot/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTranscriberApi } from '@/composables/transcriber/useTranscriberApi'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('ExportMenu')
const props = defineProps<{ recordingId: number; filename: string }>()
const api = useTranscriberApi()
const { t } = useI18n()
const exporting = ref(false)
const failed = ref(false)

const FORMATS = ['docx', 'pdf', 'srt', 'vtt'] as const
type Format = (typeof FORMATS)[number]
const items = computed(() => FORMATS.map((key) => ({ key, label: t(`transcriber.export.${key}`) })))

async function doExport(format: string) {
  failed.value = false
  exporting.value = true
  try {
    const resp = await api.exportRecording(props.recordingId, format as Format)
    if (!resp.ok) throw await httpErrorFrom(resp) // a refusal must not be saved as the file
    saveBlob(await resp.blob(), `${props.filename}.${format}`)
  } catch (err) {
    logger.error('Export failed', err)
    failed.value = true
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <div class="export-menu flex flex-col items-start gap-1">
    <BaseDropdownMenu :items="items" size="sm" @select="doExport">
      <template #trigger>
        <BaseButton variant="outline" size="sm" :disabled="exporting">
          {{ exporting ? t('transcriber.export.exporting') : t('transcriber.export.menu') }}
        </BaseButton>
      </template>
    </BaseDropdownMenu>
    <p v-if="failed" class="text-sm text-autobot-error" role="alert">{{ t('transcriber.ai.exportFailed') }}</p>
  </div>
</template>
