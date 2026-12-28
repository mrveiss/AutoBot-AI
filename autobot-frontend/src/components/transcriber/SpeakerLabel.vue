<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<script setup lang="ts">
import { nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTranscriberApi, type Speaker } from '@/composables/transcriber/useTranscriberApi'
import { useTranscriberStore } from '@/stores/transcriber/useTranscriberStore'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('SpeakerLabel')
const props = defineProps<{
  speaker?: Speaker
  /** The name shown: the store's, which follows a rename at once. */
  name: string
  locked?: boolean
}>()
const emit = defineEmits<{ (e: 'renamed'): void }>()
const { t } = useI18n()
const api = useTranscriberApi()
const store = useTranscriberStore()
const editing = ref(false)
const typed = ref('')
const failed = ref(false)
const input = ref<HTMLInputElement | null>(null)
const button = ref<HTMLButtonElement | null>(null)

async function open() {
  typed.value = props.name
  failed.value = false
  editing.value = true
  await nextTick()
  input.value?.select()
}

// The input leaving the page blurs it: `editing` is off by then, so nothing is saved twice or after Escape.
async function save() {
  if (!editing.value) return
  editing.value = false
  const name = typed.value.trim()
  const speaker = props.speaker
  if (!speaker || !name || name === props.name) return
  try {
    await api.updateSpeaker(speaker.id, name)
    store.updateSpeakerName(speaker.id, name)
    emit('renamed')
  } catch (err) {
    logger.error('Failed to rename the speaker', err)
    failed.value = true
  }
}

async function focusButton() {
  await nextTick()
  button.value?.focus()
}

function saveByKey() {
  void save()
  return focusButton()
}

function cancel() {
  editing.value = false
  return focusButton()
}
</script>

<template>
  <span class="speaker-label inline-flex flex-wrap items-center gap-1">
    <input
      v-if="editing"
      ref="input"
      v-model="typed"
      class="speaker-edit-input rounded border border-autobot-border bg-autobot-bg-input px-1"
      maxlength="100"
      :aria-label="t('transcriber.people.name')"
      @blur="save"
      @keydown.enter.prevent="saveByKey"
      @keydown.escape="cancel"
    />
    <button
      v-else-if="speaker && !locked"
      ref="button"
      type="button"
      class="speaker-chip font-semibold hover:underline"
      :aria-label="t('transcriber.speaker.rename', { name })"
      :title="t('transcriber.speaker.rename', { name })"
      @click="open"
    >
      {{ name }}
    </button>
    <span v-else class="font-semibold">{{ name }}</span>
    <span v-if="failed" class="text-sm text-autobot-error" role="alert">{{ t('transcriber.speaker.failed') }}</span>
  </span>
</template>
