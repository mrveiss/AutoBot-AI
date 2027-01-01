<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton, BaseModal, isHttpError } from '@autobot/ui'
import SpeechModelHint from '@/components/speech/SpeechModelHint.vue'
import { useTranscriberApi, type Recording } from '@/composables/transcriber/useTranscriberApi'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{ recording: Recording | null }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'queued', recording: Recording): void }>()

const { t } = useI18n()
const api = useTranscriberApi()
const logger = createLogger('RerunDialog')

const speakers = ref<number | ''>('')
const language = ref('')
const needsConfirm = ref(false)
const message = ref('')
const busy = ref(false)

watch(
  () => props.recording?.id,
  () => {
    speakers.value = ''
    language.value = ''
    needsConfirm.value = false
    message.value = ''
    busy.value = false
  },
)

async function run() {
  if (!props.recording) return
  const id = props.recording.id
  const isShown = () => props.recording?.id === id // the dialog may be open for another recording by now
  busy.value = true
  message.value = ''
  try {
    const queued = await api.rerunRecording(id, {
      expected_speakers: speakers.value || null,
      language: language.value.trim().toLowerCase() || null,
      confirm: needsConfirm.value,
    })
    emit('queued', queued)
    if (isShown()) emit('close')
  } catch (err) {
    if (!isShown()) {
      logger.error('Failed to run the recording again', err)
      return
    }
    const code = isHttpError(err) ? err.code : null
    needsConfirm.value = code === 'confirm_corrections'
    if (!needsConfirm.value) {
      logger.error('Failed to run the recording again', err)
      message.value = t(code === 'already_running' ? 'transcriber.rerun.busy' : 'transcriber.rerun.failed')
    }
  } finally {
    if (isShown() || !props.recording) busy.value = false
  }
}
</script>

<template>
  <BaseModal
    :close-label="t('ui.modal.closeDialog')"
    :model-value="recording !== null"
    :title="t('transcriber.rerun.title')"
    size="sm"
    @close="emit('close')"
  >
    <div class="rerun-fields flex flex-col gap-3">
      <label>
        {{ t('transcriber.expectedSpeakers') }}
        <input v-model.number="speakers" type="number" min="1" max="50" />
      </label>
      <label>
        {{ t('transcriber.rerun.language') }}
        <input v-model="language" type="text" maxlength="3" />
      </label>
      <SpeechModelHint :language="language" />
      <p v-if="needsConfirm" role="alert">{{ t('transcriber.rerun.confirmCorrections') }}</p>
      <p v-if="message" role="alert">{{ message }}</p>
    </div>
    <template #actions>
      <BaseButton class="rerun-run" :disabled="busy" @click="run">
        {{ t(needsConfirm ? 'transcriber.rerun.confirm' : 'transcriber.rerun.action') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>
