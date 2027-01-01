<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  DesktopConnectionSettings: how the installation's desktop stream is encoded and reconnected, and whether its
  VNC server answers. Moved from the main app's preferences (#17813).
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  BaseAlert,
  BaseBadge,
  BaseButton,
  BaseCard,
  BaseSpinner,
  BaseSwitch,
  PollingPausedAlert,
  createLogger,
} from '@autobot/ui'
import { CONNECTION_METRICS_POLL_MS } from '@/constants/api-timeouts'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import { throwUnlessLoaded, useDashboardPoller } from '@/composables/useDashboardPoller'
import {
  useDesktopConnectionApi,
  type DesktopConnectionConfig,
  type DesktopConnectionMetrics,
  type StreamQuality,
} from '@/composables/useDesktopConnectionApi'
import { useLatestLoad } from '@/composables/useLatestLoad'

const NS = 'settings.desktopConnection'
const PRESETS: Array<{ id: string; label: string; description: string; quality: StreamQuality }> = [
  { id: 'low', label: `${NS}.presetLow`, description: `${NS}.presetLowDesc`,
    quality: { compression_level: 9, quality: 2, encoding: 'tight' } },
  { id: 'medium', label: `${NS}.presetMedium`, description: `${NS}.presetMediumDesc`,
    quality: { compression_level: 6, quality: 5, encoding: 'tight' } },
  { id: 'high', label: `${NS}.presetHigh`, description: `${NS}.presetHighDesc`,
    quality: { compression_level: 3, quality: 7, encoding: 'tight' } },
  { id: 'best', label: `${NS}.presetBest`, description: `${NS}.presetBestDesc`,
    quality: { compression_level: 0, quality: 9, encoding: 'tight' } },
]

const logger = createLogger('DesktopConnectionSettings')
const { t } = useI18n()
const api = useDesktopConnectionApi()
const stored = useLatestLoad()
const state = useLatestLoad()

const settings = ref<DesktopConnectionConfig | null>(null)
const metrics = ref<DesktopConnectionMetrics | null>(null)
// kept until a read succeeds: `state` clears its error at every poll, which would make the alert blink
const metricsError = ref('')
const saving = ref(false)
const saveError = ref('')

// read from what the server holds, so the marked preset is the stored one and not the last click
const activePreset = computed(() =>
  PRESETS.find(({ quality }) =>
    quality.quality === settings.value?.quality.quality &&
    quality.compression_level === settings.value?.quality.compression_level,
  ),
)

const load = () =>
  stored.load(api.getSettings, (data) => (settings.value = data), (err) => {
    settings.value = null
    logger.error('Failed to load the desktop connection settings', err)
    return autobotApiErrorMessage(err, t(`${NS}.loadFailed`))
  })

const loadMetrics = () =>
  state.load(api.getMetrics, (data) => {
    metrics.value = data
    metricsError.value = ''
  }, (err) => {
    metrics.value = null
    logger.error('Failed to load the desktop connection state', err)
    return (metricsError.value = autobotApiErrorMessage(err, t(`${NS}.metricsFailed`)))
  })

const poller = useDashboardPoller(async () => {
  await loadMetrics()
  throwUnlessLoaded(!state.error.value)
}, CONNECTION_METRICS_POLL_MS)

async function save(change: Partial<DesktopConnectionConfig>): Promise<void> {
  if (!settings.value || saving.value) return
  const next = { ...settings.value, ...change }
  saving.value = true
  saveError.value = ''
  try {
    await api.saveSettings(next)
    settings.value = next
  } catch (err) {
    logger.error('Failed to store the desktop connection settings', err)
    saveError.value = autobotApiErrorMessage(err, t(`${NS}.saveFailed`))
    await load()
  } finally {
    saving.value = false
  }
}

onMounted(() => {
  void load()
  void poller.start('')
})
</script>

<template>
  <div class="p-6 space-y-4">
    <h2 class="text-lg font-semibold text-autobot-text-primary">
      {{ $t('settings.desktopConnection.title') }}
    </h2>

    <BaseAlert v-if="saveError" variant="error" :message="saveError" data-testid="connection-save-failed" />
    <BaseAlert
      v-if="stored.error.value"
      variant="error"
      :message="stored.error.value"
      data-testid="connection-load-failed"
    >
      <template #actions>
        <BaseButton size="sm" variant="secondary" data-testid="connection-retry" @click="load">
          {{ $t('common.polling.retry') }}
        </BaseButton>
      </template>
    </BaseAlert>
    <div v-else-if="!settings" class="flex items-center gap-2 text-sm text-autobot-text-tertiary">
      <BaseSpinner /> {{ $t('settings.desktopConnection.loading') }}
    </div>

    <BaseCard v-if="settings">
      <div class="space-y-3">
        <p class="text-sm font-semibold text-autobot-text-primary">
          {{ $t('settings.desktopConnection.qualityPreset') }}
        </p>
        <div class="flex flex-wrap gap-2">
          <BaseButton
            v-for="preset in PRESETS"
            :key="preset.id"
            size="sm"
            :variant="activePreset?.id === preset.id ? 'primary' : 'secondary'"
            :aria-pressed="activePreset?.id === preset.id"
            :disabled="saving"
            :data-testid="`preset-${preset.id}`"
            @click="save({ quality: preset.quality })"
          >
            {{ $t(preset.label) }}
          </BaseButton>
        </div>
        <p v-if="activePreset" class="text-sm text-autobot-text-tertiary">{{ $t(activePreset.description) }}</p>
        <div class="flex items-center gap-2 text-sm text-autobot-text-primary">
          <BaseSwitch
            :model-value="settings.auto_reconnect"
            :disabled="saving"
            :label="$t('settings.desktopConnection.autoReconnect')"
            @change="save({ auto_reconnect: $event })"
          />
          <span>{{ $t('settings.desktopConnection.autoReconnect') }}</span>
        </div>
        <p v-if="settings.auto_reconnect" class="text-sm text-autobot-text-tertiary">
          {{ $t('settings.desktopConnection.delay') }}
          {{ $t('settings.desktopConnection.milliseconds', { value: settings.reconnect_delay_ms }) }} &middot;
          {{ $t('settings.desktopConnection.maxAttempts') }} {{ settings.max_reconnect_attempts }}
        </p>
      </div>
    </BaseCard>

    <BaseCard>
      <div class="space-y-2 text-sm text-autobot-text-primary">
        <p class="font-semibold">{{ $t('settings.desktopConnection.connectionStatus') }}</p>
        <PollingPausedAlert
          :poller="poller"
          :message="$t('common.polling.paused')"
          :retry-label="$t('common.polling.retry')"
          @retry="poller.start('')"
        />
        <BaseAlert v-if="metricsError" variant="error" :message="metricsError" data-testid="metrics-failed">
          <template #actions>
            <BaseButton size="sm" variant="secondary" data-testid="metrics-retry" @click="loadMetrics">
              {{ $t('common.polling.retry') }}
            </BaseButton>
          </template>
        </BaseAlert>
        <div v-if="metrics" class="flex items-center gap-3" data-testid="connection-metrics">
          <span>{{ $t('settings.desktopConnection.vncServer') }}</span>
          <BaseBadge :variant="metrics.vnc_running ? 'success' : 'error'">
            {{ $t(metrics.vnc_running ? 'settings.desktopConnection.running' : 'settings.desktopConnection.stopped') }}
          </BaseBadge>
          <span v-if="metrics.latency_ms">
            {{ $t('settings.desktopConnection.latency') }}:
            {{ $t('settings.desktopConnection.milliseconds', { value: metrics.latency_ms.toFixed(1) }) }}
          </span>
        </div>
      </div>
    </BaseCard>
  </div>
</template>
