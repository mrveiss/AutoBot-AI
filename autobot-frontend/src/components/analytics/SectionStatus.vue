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
    <div
      v-if="error && !loading"
      class="section-status-compact"
      :class="{ 'section-status-compact--note': note }"
      :role="note ? 'status' : 'alert'"
      :data-testid="note ? 'section-note' : 'section-failed'"
    >
      <Icon :name="note ? 'info-circle' : 'exclamation-triangle'" />
      <span>{{ message }}</span>
      <BaseButton v-if="retryable" variant="link" size="sm" data-testid="section-retry" @click="emit('retry')">
        {{ $t('analytics.codebase.actions.retry') }}
      </BaseButton>
    </div>
    <slot />
  </template>
  <EmptyState v-else-if="loading" :description="$t('analytics.codebase.actions.loading')" data-testid="section-loading">
    <template #icon><Icon name="spinner" size="xl" /></template>
  </EmptyState>
  <EmptyState v-else-if="error" :description="message" data-testid="section-failed">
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
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseButton, EmptyState } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'

const props = withDefaults(
  defineProps<{
    loading?: boolean
    error?: string | null
    hasContent?: boolean
    /** `error` is already a full sentence, for example how a run ended: show it as it is. */
    verbatim?: boolean
    /** Off for a note beside a result that has nothing to retry. */
    retryable?: boolean
    /** Something to know about the result, not a failure. */
    note?: boolean
  }>(),
  { loading: false, error: '', hasContent: false, verbatim: false, retryable: true, note: false },
)
const emit = defineEmits<{ retry: [] }>()
const { t } = useI18n()
const message = computed(() =>
  props.verbatim ? props.error : t('analytics.codebase.sectionLoadFailed', { error: props.error }),
)
</script>

<style scoped src="@/components/analytics/styles/section-status.css"></style>
