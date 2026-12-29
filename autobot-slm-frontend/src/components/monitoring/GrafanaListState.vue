<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  What stands in for the dashboards while Grafana's list is read, could not be read, or is empty
  (#22158). The default slot shows once there is at least one dashboard.
-->
<template>
  <slot v-if="count > 0" />
  <p v-else-if="loading" role="status" class="flex items-center gap-2 text-sm text-autobot-text-secondary">
    <BaseSpinner size="sm" />{{ t(`${NS}.loadingList`) }}
  </p>
  <BaseAlert v-else-if="error" variant="error" :title="t(`${NS}.unreadableTitle`)" data-testid="grafana-unreadable">
    <p>{{ error }}</p>
    <BaseButton class="mt-3" variant="secondary" size="sm" @click="emit('retry')">
      {{ t('monitoring.grafanaDashboard.retry') }}
    </BaseButton>
  </BaseAlert>
  <EmptyState
    v-else data-testid="grafana-empty"
    :title="t(`${NS}.emptyTitle`)" :description="t(`${NS}.emptyBody`, { tag: GRAFANA_DASHBOARD_TAG })"
  />
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseSpinner, EmptyState } from '@autobot/ui'
import { GRAFANA_DASHBOARD_TAG } from '@/constants/monitoring'

defineProps<{
  /** How many dashboards there are to show. */
  count: number
  loading: boolean
  error: string | null
}>()
const emit = defineEmits<{ retry: [] }>()

const NS = 'monitoring.grafanaDashboards'
const { t } = useI18n()
</script>
