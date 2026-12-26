<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { BaseButton, BaseModal } from '@autobot/ui'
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
      class="unsaved-text mb-2 w-full"
      readonly
      rows="3"
      :value="text"
      :aria-label="t('transcriber.correct.text')"
    />
    <template #actions>
      <BaseButton variant="outline" class="unsaved-keep" @click="emit('answer', false)">{{ t('transcriber.unsaved.keep') }}</BaseButton>
      <BaseButton variant="error" class="unsaved-discard" @click="emit('answer', true)">
        {{ t('transcriber.unsaved.discard') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>
