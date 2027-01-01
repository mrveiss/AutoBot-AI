<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  ContentSourcesPanel: per content source, which of its backends answer (CONTENT_REACH probe, #10932).
  Moved from the main app's System Health page (#12637).
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseCard, BaseSpinner, createLogger, ownValue } from '@autobot/ui'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import { useContentReachHealth, type ContentReachHealth } from '@/composables/useContentReachHealth'

const NS = 'monitoring.contentSources'
const logger = createLogger('ContentSourcesPanel')
const { t } = useI18n()
const { fetchHealth } = useContentReachHealth()

// null until a read has succeeded.
const health = ref<ContentReachHealth | null>(null)
const loading = ref(false)
const error = ref('')

const STATUS = {
  ok: { variant: 'success', key: 'healthy' },
  degraded: { variant: 'warning', key: 'degraded' },
  down: { variant: 'error', key: 'down' },
  unavailable: { variant: 'neutral', key: 'unavailable' },
} as const

const badge = computed(() => {
  const status = health.value?.status ?? ''
  const known = ownValue(STATUS, status, null)
  return known ? { variant: known.variant, text: t(`${NS}.${known.key}`) } : { variant: 'neutral' as const, text: status }
})
const sourceNames = computed(() => Object.keys(health.value?.sources ?? {}))
const isLive = (source: string, backend: string): boolean => ownValue(health.value?.live, source, []).includes(backend)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const read = await fetchHealth()
    health.value = read ?? { status: 'unavailable', detail: t(`${NS}.notRegistered`), sources: {}, live: {} }
  } catch (err) {
    health.value = null
    error.value = autobotApiErrorMessage(err, t(`${NS}.error`))
    logger.error('Failed to read the content source probe', err)
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <BaseCard :title="$t('monitoring.contentSources.title')" :subtitle="$t('monitoring.contentSources.subtitle')">
    <template #actions>
      <BaseButton size="sm" variant="secondary" :disabled="loading" data-testid="content-sources-refresh" @click="load">
        {{ $t('monitoring.contentSources.refresh') }}
      </BaseButton>
    </template>

    <BaseAlert v-if="error" variant="error" :message="error" data-testid="content-sources-failed" />
    <div v-if="loading && !health" class="flex items-center gap-2 text-sm text-autobot-text-tertiary">
      <BaseSpinner /> {{ $t('monitoring.contentSources.loading') }}
    </div>
    <div v-else-if="health" class="space-y-4">
      <div class="flex items-center gap-3 text-sm text-autobot-text-secondary">
        <span>{{ $t('monitoring.contentSources.status') }}</span>
        <BaseBadge :variant="badge.variant" size="sm" data-testid="content-sources-status">{{ badge.text }}</BaseBadge>
        <span v-if="health.detail">{{ health.detail }}</span>
      </div>
      <p v-if="!sourceNames.length" class="text-sm text-autobot-text-tertiary text-center py-4">
        {{ $t('monitoring.contentSources.noSources') }}
      </p>
      <div v-for="source in sourceNames" :key="source" data-testid="content-source">
        <div class="flex items-center justify-between mb-2">
          <span class="font-medium capitalize text-autobot-text-primary">{{ source }}</span>
          <span class="text-xs text-autobot-text-tertiary">{{ $t('monitoring.contentSources.backends') }}</span>
        </div>
        <div class="flex flex-wrap gap-2">
          <BaseBadge v-for="backend in health.sources[source]" :key="backend" :variant="isLive(source, backend) ? 'success' : 'error'" size="sm">
            {{ backend }}
            <span class="sr-only">{{ isLive(source, backend) ? $t('monitoring.contentSources.live') : $t('monitoring.contentSources.down') }}</span>
          </BaseBadge>
        </div>
      </div>
    </div>
  </BaseCard>
</template>
