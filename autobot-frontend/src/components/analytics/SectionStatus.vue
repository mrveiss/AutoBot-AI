<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  The loading and failed states of a Codebase Analytics section (#24631). Without a result they take the
  section's place; with one (`hasContent`) the result stays and a failure is said above it.
-->
<template>
  <template v-if="hasContent">
    <div v-if="error && !loading" class="section-status-compact" role="alert" data-testid="section-failed">
      <Icon name="exclamation-triangle" />
      <span>{{ $t('analytics.codebase.sectionLoadFailed', { error }) }}</span>
      <BaseButton variant="link" size="sm" data-testid="section-retry" @click="emit('retry')">
        {{ $t('analytics.codebase.actions.retry') }}
      </BaseButton>
    </div>
    <slot />
  </template>
  <EmptyState v-else-if="loading" :description="$t('analytics.codebase.actions.loading')" data-testid="section-loading">
    <template #icon><Icon name="spinner" size="xl" /></template>
  </EmptyState>
  <EmptyState v-else-if="error" :description="$t('analytics.codebase.sectionLoadFailed', { error })" data-testid="section-failed">
    <template #icon><Icon name="exclamation-triangle" size="xl" /></template>
    <template #actions>
      <BaseButton variant="link" size="sm" data-testid="section-retry" @click="emit('retry')">
        {{ $t('analytics.codebase.actions.retry') }}
      </BaseButton>
    </template>
  </EmptyState>
  <slot v-else />
</template>

<script setup lang="ts">
import { BaseButton, EmptyState } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'

withDefaults(defineProps<{ loading?: boolean; error?: string | null; hasContent?: boolean }>(), {
  loading: false,
  error: '',
  hasContent: false,
})
const emit = defineEmits<{ retry: [] }>()
</script>

<style scoped src="@/components/analytics/styles/section-status.css"></style>
