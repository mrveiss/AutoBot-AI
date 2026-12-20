<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!--
  One row of the sandbox file tree: the folder/file icon and the name. The tree itself
  (nesting, expand state, ARIA, keyboard) is the kit BaseTree (#14780); this is its `node` slot.
-->
<template>
  <span class="flex items-center gap-2 min-w-0">
    <Icon
      v-if="node.is_dir"
      :name="expanded ? 'folder-open' : 'folder'"
      :style="{ color: 'var(--color-warning-light)' }"
    />
    <Icon v-else name="file-alt" :style="{ color: 'var(--text-secondary)' }" />
    <span class="truncate">{{ node.name }}</span>
  </span>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import type { SandboxTreeNode as SandboxTreeNodeType } from '@/composables/useFileSandbox'

defineProps<{ node: SandboxTreeNodeType; expanded: boolean }>()
</script>
