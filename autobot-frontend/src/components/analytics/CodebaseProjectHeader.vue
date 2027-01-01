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

<style scoped src="@/components/analytics/styles/analysis-panel-shared.css"></style>
