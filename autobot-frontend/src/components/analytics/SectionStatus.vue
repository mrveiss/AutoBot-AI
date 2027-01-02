<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  The loading and failed states of a Codebase Analytics section (#24631). Shows its content otherwise.
-->
<template>
  <EmptyState v-if="loading" :description="$t('analytics.codebase.actions.loading')" data-testid="section-loading">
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

withDefaults(defineProps<{ loading?: boolean; error?: string | null }>(), { loading: false, error: '' })
const emit = defineEmits<{ retry: [] }>()
</script>
