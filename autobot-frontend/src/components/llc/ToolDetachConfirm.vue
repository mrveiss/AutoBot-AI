<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  #14844: the question asked before a tool is detached from a role, naming the workflows that need it.
  The state and the DELETE live in `useToolDetach`; this only shows the question and answers it.
-->
<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseModal } from '@autobot/ui'
import type { DetachQuestion } from '@/composables/llc/useToolDetach'

const props = defineProps<{ question: DetachQuestion | null }>()
const emit = defineEmits<{ (e: 'confirm'): void; (e: 'cancel'): void }>()
const { t } = useI18n()

// The last question asked, so the text holds through the modal's leave transition.
const shown = ref<DetachQuestion | null>(props.question)
watch(
  () => props.question,
  (question) => {
    if (question) shown.value = question
  },
)
</script>

<template>
  <BaseModal
    :model-value="question !== null"
    role="alertdialog"
    size="sm"
    :title="t('llc.toolScreens.detachTitle', { tool: shown?.toolName ?? '' })"
    :close-label="t('ui.modal.closeDialog')"
    @close="emit('cancel')"
  >
    <div v-if="shown" class="flex flex-col gap-2" data-testid="tool-detach-confirm">
      <BaseAlert v-if="shown.unreadable" variant="warning" :message="t('llc.toolScreens.detachUnreadable')" />
      <template v-if="shown.needs.length">
        <p class="m-0">{{ t('llc.toolScreens.detachNeeds') }}</p>
        <ul class="m-0 ps-4" data-testid="tool-detach-needs">
          <li v-for="id in shown.needs" :key="id">{{ id }}</li>
        </ul>
      </template>
      <template v-if="shown.unchecked.length">
        <p class="m-0">{{ t('llc.toolScreens.detachUnchecked') }}</p>
        <ul class="m-0 ps-4" data-testid="tool-detach-unchecked">
          <li v-for="id in shown.unchecked" :key="id">{{ id }}</li>
        </ul>
      </template>
    </div>
    <template #actions>
      <BaseButton variant="secondary" data-testid="tool-detach-cancel" @click="emit('cancel')">
        {{ t('common.cancel') }}
      </BaseButton>
      <BaseButton variant="error" data-testid="tool-detach-proceed" @click="emit('confirm')">
        {{ t('llc.toolScreens.detachAnyway') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>
