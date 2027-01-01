<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * GrafanaDashboards - Full Grafana dashboard browser and viewer
 *
 * Every dashboard Grafana lists for AutoBot, by its own title and tags (#22158), embedded here
 * and one click away in Grafana itself.
 */

import { computed, onMounted, ref, watch } from 'vue'
import { BaseButton } from '@autobot/ui'
import GrafanaDashboard from '@/components/monitoring/GrafanaDashboard.vue'
import GrafanaListState from '@/components/monitoring/GrafanaListState.vue'
import { grafanaDashboardUrl, useGrafanaDashboards } from '@/composables/useGrafanaDashboards'

const ALL_TAGS = ''

const { dashboards, selected, selectedUid, loading, error, load } = useGrafanaDashboards()
const selectedTag = ref(ALL_TAGS)
const isFullscreen = ref(false)

const tags = computed(() => [...new Set(dashboards.value.flatMap((dashboard) => dashboard.tags))].sort())

const filteredDashboards = computed(() =>
  selectedTag.value === ALL_TAGS
    ? dashboards.value
    : dashboards.value.filter((dashboard) => dashboard.tags.includes(selectedTag.value)),
)

// The open dashboard is always one of those listed, so the list marks it.
watch(filteredDashboards, (shown) => {
  if (shown.length > 0 && !shown.some((dashboard) => dashboard.uid === selected.value?.uid)) selectedUid.value = shown[0].uid
})

function toggleFullscreen() {
  isFullscreen.value = !isFullscreen.value
}

onMounted(load)
</script>

<template>
  <div :class="['p-6', { 'fixed inset-0 z-(--z-50) bg-autobot-bg-primary': isFullscreen }]">
    <!-- Header -->
    <div class="flex items-center justify-between mb-6">
      <div>
        <h2 class="text-xl font-bold text-autobot-text-primary">{{ $t('monitoring.grafanaDashboards.grafanaDashboards') }}</h2>
        <p class="text-sm text-autobot-text-tertiary mt-1">{{ selected?.title }}</p>
      </div>
      <div class="flex items-center gap-2">
        <button
          @click="toggleFullscreen"
          class="px-3 py-2 text-sm font-medium text-autobot-text-secondary bg-autobot-bg-secondary border border-autobot-border-strong rounded-lg hover:bg-autobot-bg-hover flex items-center gap-2"
        >
          <svg v-if="!isFullscreen" class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 8V4m0 0h4M4 4l5 5m11-1V4m0 0h-4m4 0l-5 5M4 16v4m0 0h4m-4 0l5-5m11 5l-5-5m5 5v-4m0 4h-4" />
          </svg>
          <svg v-else class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
          </svg>
          {{ isFullscreen ? $t('monitoring.grafanaDashboards.exit') : $t('monitoring.grafanaDashboards.fullscreen') }}
        </button>
        <BaseButton
          v-if="selected" as="a" target="_blank" rel="noopener" data-testid="open-in-grafana"
          :href="grafanaDashboardUrl(selected.uid)"
        >
          <template #icon-left>
            <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14" />
            </svg>
          </template>
          {{ $t('monitoring.grafanaDashboards.openInGrafana') }}
        </BaseButton>
      </div>
    </div>

    <GrafanaListState :count="dashboards.length" :loading="loading" :error="error" @retry="load">
      <div :class="[isFullscreen ? 'flex gap-4 h-[calc(100vh-100px)]' : 'flex flex-col lg:flex-row gap-4']">
        <!-- Dashboard Selector Panel -->
        <div :class="[isFullscreen ? 'w-64 shrink-0 overflow-y-auto' : 'lg:w-64 shrink-0']">
          <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-4">
            <!-- Category Filter -->
            <label class="block mb-4">
              <span class="text-xs font-medium text-autobot-text-tertiary">{{ $t('monitoring.grafanaDashboards.category') }}</span>
              <select
                v-model="selectedTag"
                class="mt-1 w-full px-3 py-2 text-sm border border-autobot-border-strong rounded-lg bg-autobot-bg-input"
              >
                <option :value="ALL_TAGS">{{ $t('monitoring.grafanaDashboards.allCategories') }}</option>
                <option v-for="tag in tags" :key="tag" :value="tag">{{ tag }}</option>
              </select>
            </label>

            <!-- Dashboard List -->
            <div class="space-y-2">
              <button
                v-for="dash in filteredDashboards"
                :key="dash.uid"
                type="button"
                data-testid="grafana-dashboard"
                :aria-pressed="selected?.uid === dash.uid"
                @click="selectedUid = dash.uid"
                :class="[
                  'w-full px-3 py-2 text-start rounded-lg border transition-colors',
                  selected?.uid === dash.uid
                    ? 'bg-autobot-primary-bg text-autobot-primary-hover border-autobot-primary-light'
                    : 'border-transparent hover:bg-autobot-bg-hover text-autobot-text-secondary'
                ]"
              >
                <span class="block text-sm font-medium">{{ dash.title }}</span>
                <span class="block text-xs text-autobot-text-tertiary">{{ dash.tags.join(', ') }}</span>
              </button>
            </div>
          </div>
        </div>

        <!-- Dashboard Viewer -->
        <div class="flex-1 min-w-0">
          <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border overflow-hidden h-full">
            <GrafanaDashboard
              v-if="selected"
              :uid="selected.uid"
              :title="selected.title"
              :height="isFullscreen ? 'calc(100vh - 150px)' : undefined"
            />
          </div>
        </div>
      </div>
    </GrafanaListState>
  </div>
</template>
