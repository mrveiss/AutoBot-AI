<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  FileUpload: wraps the open folder's list, which takes dropped files (#22365). The header's Upload button opens the
  picker through `triggerFileSelect`. The server judges type and size, so nothing is refused here.
-->
<template>
  <BaseDropZone
    ref="dropZone"
    variant="overlay"
    :title="$t('fileBrowser.upload.dropTitle')"
    :refusal-text="() => ''"
    @files="emit('files-selected', $event)"
  >
    <slot />
  </BaseDropZone>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { BaseDropZone } from '@autobot/ui'

const emit = defineEmits<{ 'files-selected': [files: File[]] }>()

const dropZone = ref<InstanceType<typeof BaseDropZone>>()

defineExpose({ triggerFileSelect: () => dropZone.value?.open() })
</script>
