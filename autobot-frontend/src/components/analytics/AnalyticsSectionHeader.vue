<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  The one header of every Codebase Analytics section (#24631). The buttons are at the right, always in this
  order: the section's own (`actions`), Refresh, Markdown, JSON.
-->
<template>
  <div class="analytics-section-header">
    <div class="analytics-section-header__title">
      <component :is="`h${level}`">
        <Icon :name="icon" /> {{ title }}
        <span v-if="count" class="total-count">{{ count }}</span>
      </component>
      <slot name="badge" />
      <span v-if="state" class="analytics-section-header__state" role="status">{{ state }}</span>
    </div>
    <div class="analytics-section-header__actions">
      <slot name="actions" />
      <SectionButton
        v-if="refreshable"
        class="section-refresh-btn"
        icon="sync-alt"
        :label="$t('analytics.codebase.actions.refresh')"
        :loading="loading"
        :reason="refreshReason"
        @click="emit('refresh')"
      />
      <SectionExportButtons v-if="exportable" :reason="exportReason" @export="(fmt) => emit('export', fmt)" />
    </div>
  </div>
</template>

<script setup lang="ts">
import Icon, { type IconName } from '@/components/ui/Icon.vue'
import SectionButton from '@/components/analytics/SectionButton.vue'
import SectionExportButtons from '@/components/analytics/SectionExportButtons.vue'

withDefaults(
  defineProps<{
    icon: IconName
    title: string
    level?: 3 | 4
    /** The number beside the title, already worded. */
    count?: string
    /** A short state beside the heading. */
    state?: string
    refreshable?: boolean
    loading?: boolean
    refreshReason?: string
    exportable?: boolean
    exportReason?: string
  }>(),
  { level: 3, count: '', state: '', refreshable: true, loading: false, refreshReason: '', exportable: true, exportReason: '' },
)

const emit = defineEmits<{ refresh: []; export: [format: 'md' | 'json'] }>()
</script>

<style scoped src="@/components/analytics/styles/section-header.css"></style>
