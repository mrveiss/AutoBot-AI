<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  The card naming the selected code source above the Codebase Analytics page (#1713).
-->
<template>
  <div class="project-header-card">
    <div class="project-header-info">
      <div class="project-header-name">
        <Icon :name="source.source_type === 'github' ? 'code-branch' : 'folder'" />
        {{ source.name }}
        <!-- GH#11129: LLC project label when this source is linked to a project -->
        <span v-if="projectLabel" class="project-header-llc-label">
          {{ projectLabel }}
        </span>
      </div>
      <div class="project-header-meta">
        <span v-if="source.repo" class="project-meta-item">
          <Icon name="code-branch" />
          {{ source.repo }}
        </span>
        <span v-if="source.branch" class="project-meta-item">
          <Icon name="tag" />
          {{ source.branch }}
        </span>
        <span class="project-meta-item" :class="'status-' + (source.status || 'unknown')">
          <Icon name="circle" />
          {{ source.status || $t('analytics.codebase.shared.statusUnknown') }}
        </span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import Icon from '@/components/ui/Icon.vue'
import type { CodeSource } from '@/types/analytics'

defineProps<{ source: CodeSource; projectLabel?: string | null }>()
</script>

<style scoped>
/* Project Header Card (#1713) */
.project-header-card {
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  padding: var(--spacing-4) var(--spacing-5);
  margin-bottom: var(--spacing-4);
  border-left: 4px solid var(--accent-primary);
  box-shadow: var(--shadow-sm);
}

.project-header-name {
  font-size: 1.15em;
  font-weight: var(--font-semibold);
  color: var(--text-primary);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.project-header-meta {
  display: flex;
  gap: var(--spacing-4);
  margin-top: var(--spacing-2);
  flex-wrap: wrap;
}

.project-meta-item {
  font-size: var(--text-sm);
  color: var(--text-muted);
  display: flex;
  align-items: center;
  gap: var(--spacing-1);
}

.project-meta-item.status-ready { color: var(--ok-fg); }
.project-meta-item.status-syncing { color: var(--warn-fg); }
.project-meta-item.status-error { color: var(--alert-text); }

/* GH#11129: LLC project label displayed next to source name */
.project-header-llc-label {
  font-size: 0.75em;
  font-weight: 500;
  color: var(--color-accent-text, var(--color-accent));
  background: var(--bg-hover);
  padding: 0.125rem 0.5rem;
  border-radius: 999px;
}
</style>
