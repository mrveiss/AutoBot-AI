<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<template>
  <div class="sandbox-file-browser">
    <div class="sbfb-header">
      <h3 class="sbfb-title">
        <Icon name="folder-open" />
        Sandbox Files
      </h3>
      <BaseButton variant="secondary" size="sm"
        :disabled="loading"
        :aria-label="loading ? 'Loading…' : 'Refresh sandbox files'"
        @click="refresh"
      >
        <i :class="['fas', loading ? 'fa-spinner fa-spin' : 'fa-sync-alt']"></i>
        Refresh
      </BaseButton>
    </div>

    <div v-if="error" class="sbfb-error" role="alert">
      <Icon name="exclamation-circle" />
      <span>{{ error }}</span>
      <button class="btn-dismiss" :aria-label="'Dismiss error'" @click="clearError">
        <Icon name="times" />
      </button>
    </div>

    <!-- Stats banner -->
    <div v-if="stats" class="sbfb-stats">
      <span class="stat-item" title="Total files">
        <Icon name="file" /> {{ stats.total_files }} files
      </span>
      <span class="stat-item" title="Total directories">
        <Icon name="folder" /> {{ stats.total_directories }} dirs
      </span>
      <span class="stat-item" title="Total size">
        <Icon name="database" /> {{ stats.total_size_mb.toFixed(2) }} MB
      </span>
      <span class="stat-item" title="Max file size">
        <Icon name="cube" /> max {{ stats.max_file_size_mb }} MB
      </span>
    </div>

    <!-- File tree -->
    <div v-if="loading && tree.length === 0" class="sbfb-loading">
      <Icon name="spinner" class="animate-spin" /> {{ $t('sandboxFileTree.loading') }}
    </div>
    <BaseTree
      v-else
      v-model:expanded="expanded"
      v-model:selected="selected"
      :items="tree"
      :label="$t('sandboxFileTree.label')"
      :get-key="nodeKey"
      :get-label="nodeName"
      :get-children="nodeChildren"
      @activate="toggleDirectory"
    >
      <template #node="{ item, expanded: open }">
        <SandboxTreeNode :node="item" :expanded="open" />
      </template>
      <template #empty>
        <div class="sbfb-empty">
          <Icon name="folder-open" />
          <span>{{ $t('sandboxFileTree.empty') }}</span>
        </div>
      </template>
    </BaseTree>
  </div>
</template>

<script setup lang="ts">
import { BaseButton, BaseTree } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import { onMounted, ref } from 'vue'
import { useFileSandbox } from '@/composables/useFileSandbox'
import type { SandboxTreeNode as SandboxTreeNodeType } from '@/composables/useFileSandbox'
import SandboxTreeNode from './SandboxTreeNode.vue'

const { tree, stats, loading, error, getTree, getStats, clearError } = useFileSandbox()

const nodeKey = (node: SandboxTreeNodeType): string => node.path
const nodeName = (node: SandboxTreeNodeType): string => node.name
const nodeChildren = (node: SandboxTreeNodeType): SandboxTreeNodeType[] | undefined => node.children

const expanded = ref(new Set<string>())
const selected = ref<string | null>(null)

// A directory opens and closes when chosen, as the hand-rolled rows did; the kit handles the arrows.
function toggleDirectory(node: SandboxTreeNodeType): void {
  if (!node.is_dir || !node.children?.length) return
  const next = new Set(expanded.value)
  if (!next.delete(node.path)) next.add(node.path)
  expanded.value = next
}

async function refresh(): Promise<void> {
  await Promise.all([getTree(), getStats()])
}

onMounted(refresh)
</script>

<style scoped>
.sandbox-file-browser {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  padding: 1rem;
  background: var(--bg-secondary);
  border-radius: 0.5rem;
  border: 1px solid var(--border-color, rgba(255, 255, 255, 0.1));
}

.sbfb-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.sbfb-title {
  margin: 0;
  font-size: 0.95rem;
  font-weight: 600;
  color: var(--text-primary);
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.sbfb-error {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.5rem 0.75rem;
  background: rgba(239, 68, 68, 0.15);
  border: 1px solid rgba(239, 68, 68, 0.3);
  border-radius: 0.375rem;
  color: var(--color-error-light);
  font-size: 0.85rem;
}

.sbfb-error .btn-dismiss {
  margin-left: auto;
  background: none;
  border: none;
  cursor: pointer;
  color: var(--color-error-light);
  padding: 0;
  line-height: 1;
}

.sbfb-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem 1rem;
  padding: 0.5rem 0.75rem;
  background: var(--bg-tertiary, rgba(255, 255, 255, 0.04));
  border-radius: 0.375rem;
}

.stat-item {
  font-size: 0.8rem;
  color: var(--text-secondary, rgba(255, 255, 255, 0.6));
  display: flex;
  align-items: center;
  gap: 0.35rem;
}

.sbfb-loading,
.sbfb-empty {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  color: var(--text-secondary, rgba(255, 255, 255, 0.4));
  font-size: 0.875rem;
  padding: 1rem 0.5rem;
  justify-content: center;
}

</style>
