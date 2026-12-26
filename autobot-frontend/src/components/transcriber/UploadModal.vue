<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useTranscriberApi } from '@/composables/transcriber/useTranscriberApi'
import type { Recording } from '@/composables/transcriber/useTranscriberApi'
import { createLogger } from '@/utils/debugUtils'
import { BaseButton, BaseModal } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
const { t } = useI18n()

const logger = createLogger('UploadModal')
const MAX_SPEAKERS = 50
const props = defineProps<{ projectId: number; open: boolean }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'uploaded', r: Recording): void }>()
const api = useTranscriberApi()
const file = ref<File | null>(null)
const uploading = ref(false)
const dragover = ref(false)
const expectedSpeakers = ref<number | ''>('')
const failed = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

const speakersValid = computed(() => {
  const count = expectedSpeakers.value
  return count === '' || (Number.isInteger(count) && count >= 1 && count <= MAX_SPEAKERS)
})

watch(() => props.open, () => { failed.value = false })

const ACCEPT = '.wav,.mp3,.mp4,.m4a,.ogg,.flac,.webm'

function onDrop(e: DragEvent) {
  dragover.value = false
  const f = e.dataTransfer?.files[0]
  if (f) file.value = f
}

async function upload() {
  if (!file.value || !speakersValid.value) return
  uploading.value = true
  failed.value = false
  try {
    const rec = await api.uploadRecording(
      props.projectId,
      file.value,
      expectedSpeakers.value || null,
    )
    emit('uploaded', rec)
    expectedSpeakers.value = ''
    emit('close')
  } catch (err) {
    logger.error('Upload failed', err)
    failed.value = true
  } finally {
    uploading.value = false
    file.value = null
  }
}
</script>

<template>
  <BaseModal
    :close-label="t('ui.modal.closeDialog')"
    :model-value="open"
    :title="t('transcriber.upload.title')"
    size="sm"
    @close="emit('close')"
  >
    <!-- A button, so that the keyboard opens the file chooser too. -->
    <button
      type="button"
      class="drop-zone w-full cursor-pointer break-words rounded-lg border-2 border-dashed border-autobot-border p-6 text-center text-autobot-text-secondary"
      :class="{ 'drop-zone-active bg-autobot-bg-hover': dragover }"
      @dragover.prevent="dragover = true"
      @dragleave="dragover = false"
      @drop.prevent="onDrop"
      @click="fileInput?.click()"
    >
      {{ file ? file.name : t('transcriber.upload.drop') }}
    </button>
    <input
      ref="fileInput"
      type="file"
      :accept="ACCEPT"
      class="hidden"
      @change="file = ($event.target as HTMLInputElement).files?.[0] ?? null"
    />

    <label class="speaker-count">
      {{ t('transcriber.expectedSpeakers') }}
      <input v-model.number="expectedSpeakers" type="number" min="1" :max="MAX_SPEAKERS" class="speaker-count-input" />
    </label>

    <p v-if="!speakersValid" role="alert">{{ t('transcriber.upload.speakerRange', { max: MAX_SPEAKERS }) }}</p>
    <p v-if="failed" role="alert">{{ t('transcriber.upload.failed') }}</p>

    <template #actions>
      <BaseButton class="upload-submit" :disabled="!file || uploading || !speakersValid" @click="upload">
        {{ uploading ? t('transcriber.upload.uploading') : t('transcriber.upload.submit') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>
