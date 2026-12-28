<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * GrafanaDashboard.vue - Grafana Dashboard Embedding Component for SLM Admin
 *
 * Embeds one Grafana dashboard, named by the uid Grafana gave it, in the console's own light or
 * dark scheme (#22158). Which dashboards exist is useGrafanaDashboards' question.
 */

import { computed, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseSpinner, colorSchemeFor } from '@autobot/ui'
import { GRAFANA_HEIGHT_PX, GRAFANA_REFRESH, GRAFANA_TIMEOUT_MS, GRAFANA_TIME_RANGE } from '@/constants/monitoring'
import { grafanaDashboardUrl } from '@/composables/useGrafanaDashboards'
import { useSlmTheme } from '@/composables/useSlmTheme'

interface Props {
  uid: string
  title: string
  timeRange?: string
  refresh?: string
  width?: string | number
  height?: string | number
  showControls?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  timeRange: GRAFANA_TIME_RANGE,
  refresh: GRAFANA_REFRESH,
  width: '100%',
  height: GRAFANA_HEIGHT_PX,
  showControls: true,
})

const emit = defineEmits<{
  (e: 'load'): void
  (e: 'error', error: string): void
  (e: 'timeRangeChange', range: string): void
  (e: 'refreshChange', interval: string): void
}>()

const NS = 'monitoring.grafanaDashboard'
const { t } = useI18n()
const { theme } = useSlmTheme()

const loading = ref(true)
const error = ref<string | null>(null)
const isFullscreen = ref(false)
const selectedTimeRange = ref(props.timeRange)
const selectedRefresh = ref(props.refresh)
/** Counts the retries: a new key mounts a new iframe, which asks Grafana again. */
const attempt = ref(0)
let loadTimer: ReturnType<typeof setTimeout> | undefined

interface Choice { value: string; label: string }

/** The choices, with the configured one among them: it stays there after another is picked. */
function withConfigured(choices: Choice[], configured: string): Choice[] {
  if (choices.some((choice) => choice.value === configured)) return choices
  return [{ value: configured, label: configured }, ...choices]
}

const timeRanges = computed(() => withConfigured([
  { value: 'now-15m', label: t(`${NS}.last15Minutes`) },
  { value: 'now-1h', label: t(`${NS}.last1Hour`) },
  { value: 'now-6h', label: t(`${NS}.last6Hours`) },
  { value: 'now-1d', label: t(`${NS}.last24Hours`) },
  { value: 'now-7d', label: t(`${NS}.last7Days`) },
], props.timeRange))

const refreshRates = computed(() => withConfigured([
  { value: '5s', label: t(`${NS}.refresh5s`) },
  { value: '10s', label: t(`${NS}.refresh10s`) },
  { value: '30s', label: t(`${NS}.refresh30s`) },
  { value: '1m', label: t(`${NS}.refresh1m`) },
  { value: 'off', label: t(`${NS}.refreshOff`) },
], props.refresh))

const dashboardUrl = computed(() => grafanaDashboardUrl(props.uid, {
  theme: colorSchemeFor(theme.value),
  kiosk: 'tv',
  from: selectedTimeRange.value,
  to: 'now',
  refresh: selectedRefresh.value,
}))

const frameHeight = computed(() => {
  if (isFullscreen.value) return 'calc(100vh - 50px)'
  return typeof props.height === 'number' ? `${props.height}px` : props.height
})
const iframeStyle = computed(() => ({
  width: typeof props.width === 'number' ? `${props.width}px` : props.width,
  height: frameHeight.value,
}))

const fullscreenLabel = computed(() => t(isFullscreen.value ? `${NS}.exitFullscreen` : `${NS}.enterFullscreen`))

function settle(message: string | null) {
  clearTimeout(loadTimer)
  loading.value = false
  error.value = message
}

function fail(message: string) {
  settle(message)
  emit('error', message)
}

/** A page that comes after all is shown, but its attempt was already reported as failed. */
function onIframeLoad() {
  const late = error.value !== null
  settle(null)
  if (!late) emit('load')
}

/** A dashboard starts to load: show that, and say so when Grafana takes too long. */
function begin() {
  clearTimeout(loadTimer)
  loading.value = true
  error.value = null
  loadTimer = setTimeout(() => fail(t(`${NS}.tooSlow`)), GRAFANA_TIMEOUT_MS)
}

function retry() {
  attempt.value++
  begin()
}

watch(() => props.timeRange, (newRange) => {
  selectedTimeRange.value = newRange
})

watch(() => props.refresh, (newRefresh) => {
  selectedRefresh.value = newRefresh
})

// Another dashboard, range, rate or theme is a new page in the iframe.
watch(dashboardUrl, begin, { immediate: true })

onUnmounted(() => clearTimeout(loadTimer))
</script>

<template>
  <div class="grafana-embed" :class="{ 'fullscreen': isFullscreen }">
    <!-- The iframe is hidden while one of these shows, so they give the box its height. -->
    <div v-if="loading" class="overlay" role="status" :style="{ minHeight: frameHeight }">
      <BaseSpinner size="md" />
      <p class="text-sm text-autobot-text-secondary mt-2">{{ t(`${NS}.loadingValue0`, { value0: title }) }}</p>
    </div>

    <div v-if="error" class="overlay" :style="{ minHeight: frameHeight }">
      <BaseAlert variant="error" :message="error" />
      <BaseButton class="mt-4" @click="retry">{{ t(`${NS}.retry`) }}</BaseButton>
    </div>

    <!-- Iframe -->
    <iframe
      v-show="!loading && !error"
      :key="attempt"
      :src="dashboardUrl"
      :title="title"
      :style="iframeStyle"
      @load="onIframeLoad"
      @error="fail(t(`${NS}.unreachable`))"
    />

    <!-- They stay while it loads or fails: a choice keeps its focus, and fullscreen can always be left. -->
    <div v-if="showControls" class="controls">
      <select
        v-model="selectedTimeRange" class="select-sm" :aria-label="t(`${NS}.timeRange`)"
        @change="emit('timeRangeChange', selectedTimeRange)"
      >
        <option v-for="range in timeRanges" :key="range.value" :value="range.value">{{ range.label }}</option>
      </select>

      <select
        v-model="selectedRefresh" class="select-sm" :aria-label="t(`${NS}.refreshRate`)"
        @change="emit('refreshChange', selectedRefresh)"
      >
        <option v-for="rate in refreshRates" :key="rate.value" :value="rate.value">{{ rate.label }}</option>
      </select>

      <BaseButton
        class="ms-auto" variant="secondary" size="sm" :title="fullscreenLabel" :aria-label="fullscreenLabel"
        @click="isFullscreen = !isFullscreen"
      >
        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path
            stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
            :d="isFullscreen ? 'M6 18L18 6M6 6l12 12' : 'M4 8V4m0 0h4M4 4l5 5m11-1V4m0 0h-4m4 0l-5 5M4 16v4m0 0h4m-4 0l5-5m11 5l-5-5m5 5v-4m0 4h-4'"
          />
        </svg>
      </BaseButton>
    </div>
  </div>
</template>

<style scoped>
.grafana-embed {
  position: relative;
  width: 100%;
  border-radius: var(--radius-lg);
  overflow: hidden;
  background: var(--bg-tertiary);
  border: 1px solid var(--border);
}

.grafana-embed.fullscreen {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: var(--z-maximum);
  border-radius: 0;
}

.overlay {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: var(--spacing-4);
  background: var(--surface2);
}

.controls {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  padding: var(--spacing-2) var(--spacing-4);
  background: var(--surface2);
  border-top: 1px solid var(--border);
}

.select-sm {
  padding: 6px var(--spacing-3);
  background: var(--bg-input);
  border: 1px solid var(--border);
  border-radius: var(--radius-default);
  font-size: var(--text-sm);
  cursor: pointer;
}

iframe {
  display: block;
  border: none;
}
</style>
