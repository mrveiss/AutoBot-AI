<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  One row of the sandbox file tree: the folder or file icon and the name. The tree itself (nesting, expand state,
  ARIA, keyboard) is the kit BaseTree (#14780); this is its `node` slot.
-->
<script setup lang="ts">
import { computed } from 'vue'
import type { SandboxTreeNode as SandboxTreeNodeType } from '@/composables/useFileSandbox'

const props = defineProps<{ node: SandboxTreeNodeType; expanded: boolean }>()

const FOLDER = 'M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z'
const OPEN_FOLDER = 'M5 19a2 2 0 01-2-2V7a2 2 0 012-2h4l2 2h6a2 2 0 012 2v1M5 19h13l3-8H8l-3 8z'
const FILE = 'M7 3h7l5 5v11a2 2 0 01-2 2H7a2 2 0 01-2-2V5a2 2 0 012-2zm7 0v5h5'

const isDirectory = computed(() => props.node.type === 'directory')
const icon = computed(() => {
  if (!isDirectory.value) return FILE
  return props.expanded ? OPEN_FOLDER : FOLDER
})
</script>

<template>
  <span class="flex items-center gap-2 min-w-0" :data-node-type="node.type">
    <svg
      class="w-4 h-4 shrink-0"
      :class="isDirectory ? 'text-autobot-warning' : 'text-autobot-text-secondary'"
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
      aria-hidden="true"
    >
      <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" :d="icon" />
    </svg>
    <span class="truncate">{{ node.name }}</span>
  </span>
</template>
