<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ChatFilePanelUpload -- the Chat files panel's upload target (#22349): the kit's drop zone (#22365), with the kit
  progress bar while an upload is between 1 and 99 percent. The server judges type and size, so nothing is refused here.
-->
<template>
  <div class="p-3 border-b border-autobot-border shrink-0">
    <BaseDropZone
      compact
      :title="$t('chat.filePanel.clickOrDrag')"
      :active-title="$t('chat.filePanel.dropFiles')"
      :browse-label="$t('ui.fileDrop.browse')"
      :disabled="loading"
      :refusal-text="() => ''"
      data-testid="upload-target"
      @files="emit('files', $event)"
    >
      <template #icon><Icon name="cloud-upload-alt" class="text-2xl" /></template>
    </BaseDropZone>
    <div v-if="progress > 0 && progress < 100" class="mt-2" data-testid="upload-progress">
      <div class="flex items-center justify-between text-xs text-autobot-text-secondary mb-1">
        <span>{{ $t('chat.filePanel.uploading') }}</span>
        <span>{{ progress }}%</span>
      </div>
      <BaseProgress :value="progress" :label="$t('chat.filePanel.uploading')" size="sm" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { BaseDropZone, BaseProgress } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'

defineProps<{ loading: boolean; progress: number }>()
const emit = defineEmits<{ files: [files: File[]] }>()
</script>
