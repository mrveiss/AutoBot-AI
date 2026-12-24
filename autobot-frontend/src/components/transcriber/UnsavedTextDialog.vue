<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { BaseModal } from '@autobot/ui'
import { useI18n } from 'vue-i18n'

/** Asks before typed text is dropped, and shows it so that it can be copied. */
defineProps<{ texts: string[] | null }>()
const emit = defineEmits<{ (e: 'answer', discard: boolean): void }>()
const { t } = useI18n()
</script>

<template>
  <BaseModal
    :close-label="t('ui.modal.closeDialog')"
    :model-value="texts !== null"
    :title="t('transcriber.unsaved.title')"
    size="sm"
    @close="emit('answer', false)"
  >
    <p>{{ t('transcriber.unsaved.explain') }}</p>
    <textarea
      v-for="(text, index) in texts ?? []"
      :key="index"
      class="unsaved-text"
      readonly
      rows="3"
      :value="text"
      :aria-label="t('transcriber.correct.text')"
    />
    <template #actions>
      <button type="button" class="btn unsaved-keep" @click="emit('answer', false)">{{ t('transcriber.unsaved.keep') }}</button>
      <button type="button" class="btn btn-danger unsaved-discard" @click="emit('answer', true)">
        {{ t('transcriber.unsaved.discard') }}
      </button>
    </template>
  </BaseModal>
</template>

<style scoped>
.unsaved-text {
  width: 100%;
  margin-bottom: 0.5rem;
}
</style>
