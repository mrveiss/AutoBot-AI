<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  SandboxFilesSettings: the file inspector of the code-execution sandbox (#7773). Moved from the main app (#17815).
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseCard, BaseSpinner, BaseTree } from '@autobot/ui'
import { useFileSandbox, type SandboxTreeNode as SandboxTreeNodeType } from '@/composables/useFileSandbox'
import SandboxTreeNode from './SandboxTreeNode.vue'

const NS = 'settings.sandboxFiles'
const { t } = useI18n()
const { tree, stats, loading, error, getTree, getStats, clearError } = useFileSandbox()

const nodeKey = (node: SandboxTreeNodeType): string => node.path
const nodeName = (node: SandboxTreeNodeType): string => node.name
const nodeChildren = (node: SandboxTreeNodeType): SandboxTreeNodeType[] | undefined => node.children

const expanded = ref(new Set<string>())
const selected = ref<string | null>(null)

const figures = computed(() => {
  const s = stats.value
  if (!s) return []
  return [
    { title: t(`${NS}.totalFiles`), text: t(`${NS}.files`, { count: s.total_files }) },
    { title: t(`${NS}.totalDirectories`), text: t(`${NS}.dirs`, { count: s.total_directories }) },
    { title: t(`${NS}.totalSize`), text: t(`${NS}.size`, { size: s.total_size_mb.toFixed(2) }) },
    { title: t(`${NS}.maxFileSize`), text: t(`${NS}.maxSize`, { size: s.max_file_size_mb }) },
  ]
})

// A directory opens and closes when chosen; the kit tree handles the arrows.
function toggleDirectory(node: SandboxTreeNodeType): void {
  if (node.type !== 'directory' || !node.children?.length) return
  const next = new Set(expanded.value)
  if (!next.delete(node.path)) next.add(node.path)
  expanded.value = next
}

async function refresh(): Promise<void> {
  await Promise.all([getTree(), getStats()])
}

onMounted(refresh)
</script>

<template>
  <div class="p-6 space-y-4">
    <div>
      <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.sandboxFiles.title') }}</h2>
      <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.sandboxFiles.subtitle') }}</p>
    </div>
    <BaseCard :title="$t('settings.sandboxFiles.heading')">
      <template #actions>
        <BaseButton size="sm" variant="secondary" :disabled="loading" data-testid="sandbox-refresh" @click="refresh">
          {{ $t('common.refresh') }}
        </BaseButton>
      </template>

      <BaseAlert
        v-if="error"
        variant="error"
        class="mb-3"
        :message="error"
        dismissible
        :dismiss-label="$t('settings.sandboxFiles.dismissError')"
        data-testid="sandbox-failed"
        @dismiss="clearError"
      />
      <div v-if="figures.length" class="flex flex-wrap gap-4 mb-3 text-xs text-autobot-text-secondary">
        <span v-for="figure in figures" :key="figure.title" :title="figure.title">{{ figure.text }}</span>
      </div>

      <div v-if="loading && !tree" class="flex items-center gap-2 text-sm text-autobot-text-tertiary">
        <BaseSpinner /> {{ $t('settings.sandboxFiles.loading') }}
      </div>
      <BaseTree
        v-else-if="tree"
        v-model:expanded="expanded"
        v-model:selected="selected"
        :items="tree"
        :label="$t('settings.sandboxFiles.label')"
        :get-key="nodeKey"
        :get-label="nodeName"
        :get-children="nodeChildren"
        @activate="toggleDirectory"
      >
        <template #node="{ item, expanded: open }">
          <SandboxTreeNode :node="item" :expanded="open" />
        </template>
        <template #empty>
          <p class="text-sm text-autobot-text-tertiary text-center py-4">{{ $t('settings.sandboxFiles.empty') }}</p>
        </template>
      </BaseTree>
    </BaseCard>
  </div>
</template>
