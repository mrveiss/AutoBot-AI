<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * RestartConfirmDialog - Restart confirmation modal (Issue #850 Phase 2)
 *
 * Confirmation dialog for restarting services (single or all).
 * Used across orchestration views for consistent confirmation UX.
 */

import { computed } from 'vue'
import { BaseModal, sanitizeHtml, BaseSpinner, Icon } from '@autobot/ui'

interface Props {
  show: boolean
  title?: string
  message: string
  confirmButtonText?: string
  isProcessing?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  title: 'Confirm Action',
  confirmButtonText: 'Confirm',
  isProcessing: false,
})

// #19118: message carries i18n markup plus interpolated hostnames/service names -- inline
// formatting only, no links.
const safeMessage = computed(() => sanitizeHtml(props.message, 'knowledge'))

const emit = defineEmits<{
  confirm: []
  cancel: []
}>()
</script>

<template>
  <BaseModal
    :model-value="show"
    :title="title"
    size="sm"
    :locked="isProcessing"
    :close-label="$t('ui.modal.closeDialog')"
    @close="emit('cancel')"
  >
    <template #title>
      <Icon name="exclamation-triangle" size="lg" class="mr-2 text-autobot-warning" />
      {{ title }}
    </template>
    <div class="text-sm text-autobot-text-secondary" v-html="safeMessage"></div>

    <template #actions>
      <button
        @click="emit('cancel')"
        :disabled="isProcessing"
        class="px-4 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover disabled:opacity-50"
      >
        {{ $t('orchestration.restartConfirmDialog.cancel') }}
      </button>
      <button
        @click="emit('confirm')"
        :disabled="isProcessing"
        class="px-4 py-2 text-sm font-medium text-(--text-on-warning) bg-autobot-warning rounded-lg hover:bg-autobot-warning-hover disabled:opacity-50 flex items-center gap-2"
      >
        <BaseSpinner v-if="isProcessing" size="sm" />
        {{ confirmButtonText }}
      </button>
    </template>
  </BaseModal>
</template>
