<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  FeatureFlagsSettings: the access control enforcement mode, per-endpoint overrides, their change history and the
  violation figures. Moved from the main app's preferences (#4273, #17813).
-->
<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseSpinner, createLogger, useToast } from '@autobot/ui'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import { useLatestLoad } from '@/composables/useLatestLoad'
import {
  useFeatureFlagsApi,
  type AdminReply,
  type EnforcementMode,
  type FeatureFlagsStatus,
  type ViolationStatistics,
} from '@/composables/useFeatureFlagsApi'
import AccessMetrics from './AccessMetrics.vue'
import EndpointEnforcement from './EndpointEnforcement.vue'
import EnforcementModeSelector from './EnforcementModeSelector.vue'
import FlagChangeHistory from './FlagChangeHistory.vue'

const NS = 'settings.featureFlags'
const logger = createLogger('FeatureFlagsSettings')
const { t } = useI18n()
const { showToast } = useToast()
const api = useFeatureFlagsApi()

const loading = ref(false)
const updating = ref(false)
const error = ref('')
const operationError = ref('')
const status = ref<FeatureFlagsStatus | null>(null)
const metrics = ref<ViolationStatistics | null>(null)
const metricsLoad = useLatestLoad()
const { loading: loadingMetrics, error: metricsError } = metricsLoad
const days = ref(7)

async function loadStatus(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const reply = await api.getStatus()
    if (!reply.success || !reply.data) throw new Error(t(`${NS}.failedToLoadStatus`))
    status.value = reply.data
  } catch (err) {
    status.value = null
    error.value = autobotApiErrorMessage(err, t(`${NS}.loadError`))
    logger.error('Failed to load feature flags', err)
  } finally {
    loading.value = false
  }
}

// Its own load: the figures failing must not discard the status that did load. Only the newest answer counts.
async function loadMetrics(period = days.value): Promise<boolean> {
  days.value = period
  let read = false
  await metricsLoad.load(
    async () => {
      const reply = await api.getMetrics(period)
      if (!reply.success) throw new Error(t(`${NS}.failedToLoadMetrics`))
      return reply.data ?? null
    },
    (data) => {
      metrics.value = data
      read = true
    },
    (err) => {
      metrics.value = null // unread figures are not "no violations"
      logger.warn('Access control metrics unavailable', err)
      return autobotApiErrorMessage(err, t(`${NS}.failedToLoadMetrics`))
    },
  )
  return read
}

const loadAll = () => Promise.all([loadStatus(), loadMetrics()])

async function change(call: () => Promise<AdminReply>, done: string, failed: string): Promise<boolean> {
  updating.value = true
  operationError.value = ''
  try {
    const reply = await call()
    if (!reply.success) throw new Error(reply.message || t(failed))
    showToast(t(done), 'success')
    return true
  } catch (err) {
    operationError.value = autobotApiErrorMessage(err, t(failed))
    logger.error('Failed to change access control enforcement', err)
    return false
  } finally {
    updating.value = false
  }
}

async function onModeChange(mode: EnforcementMode): Promise<void> {
  if (await change(() => api.setMode(mode), `${NS}.modeUpdatedSuccess`, `${NS}.failedToUpdateMode`)) await loadStatus()
}

async function saveOverride(endpoint: string, mode: EnforcementMode, kind: 'Added' | 'Updated'): Promise<void> {
  const done = kind === 'Added' ? `${NS}.overrideAddedSuccess` : `${NS}.overrideUpdatedSuccess`
  const failed = kind === 'Added' ? `${NS}.failedToAddOverride` : `${NS}.failedToUpdateOverride`
  const stored = await change(() => api.setEndpointMode(endpoint, mode), done, failed)
  if (stored && status.value) status.value.endpoint_overrides[endpoint] = mode
}

async function onRemove(endpoint: string): Promise<void> {
  const call = () => api.removeEndpointMode(endpoint)
  const removed = await change(call, `${NS}.overrideRemovedSuccess`, `${NS}.failedToRemoveOverride`)
  if (removed && status.value) delete status.value.endpoint_overrides[endpoint]
}

async function onRefreshMetrics(period: number): Promise<void> {
  if (await loadMetrics(period)) showToast(t(`${NS}.metricsRefreshed`), 'success')
}

function onView(name: string): void {
  showToast(t(`${NS}.viewingMetrics`, { name }), 'info')
}

onMounted(loadAll)
</script>

<template>
  <div class="p-6 space-y-6">
    <div>
      <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.featureFlags.title') }}</h2>
      <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.featureFlags.subtitle') }}</p>
    </div>

    <div v-if="loading && !status" class="flex items-center gap-2 text-sm text-autobot-text-tertiary">
      <BaseSpinner /> {{ $t('settings.featureFlags.loading') }}
    </div>
    <BaseAlert v-else-if="error" variant="error" :message="error" data-testid="flags-failed">
      <template #actions>
        <BaseButton size="sm" variant="secondary" data-testid="flags-retry" @click="loadAll">
          {{ $t('settings.featureFlags.retry') }}
        </BaseButton>
      </template>
    </BaseAlert>

    <template v-else-if="status">
      <BaseAlert v-if="operationError" variant="error" :message="operationError" data-testid="flags-change-failed" />
      <EnforcementModeSelector :current-mode="status.current_mode" :loading="updating" @update:mode="onModeChange" />
      <EndpointEnforcement
        :overrides="status.endpoint_overrides"
        :global-mode="status.current_mode"
        :loading="updating"
        @add="(endpoint, mode) => saveOverride(endpoint, mode, 'Added')"
        @update="(endpoint, mode) => saveOverride(endpoint, mode, 'Updated')"
        @remove="onRemove"
      />
      <FlagChangeHistory :history="status.history" :loading="loading" />
      <AccessMetrics
        :metrics="metrics"
        :loading="loadingMetrics"
        :error="metricsError"
        :days="days"
        @retry="loadAll"
        @refresh="onRefreshMetrics"
        @view-endpoint="onView"
        @view-user="onView"
      />
    </template>
  </div>
</template>
