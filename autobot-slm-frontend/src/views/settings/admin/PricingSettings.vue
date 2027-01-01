<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  PricingSettings: per-source refresh freshness of the model price table, a refresh on demand, and manual price
  overrides (#16825). Moved from the main app (#17815).
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseCard, BaseSpinner, EmptyState, createDateFormatter, createLogger } from '@autobot/ui'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import { useAdminPricingApi, type ProviderRefreshStatus, type RefreshSummary } from '@/composables/useAdminPricingApi'
import PricingOverrideCard from './PricingOverrideCard.vue'

const NS = 'settings.pricing'
const logger = createLogger('PricingSettings')
const { t } = useI18n()
const { fetchStatus, refreshNow } = useAdminPricingApi()

const loading = ref(false)
const refreshing = ref(false)
const error = ref('')
const status = ref<Record<string, ProviderRefreshStatus> | null>(null)
const lastSummary = ref<RefreshSummary | null>(null)

const providers = computed(() => Object.entries(status.value ?? {}))
const formatTime = createDateFormatter({ emptyText: () => t(`${NS}.never`) })

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    status.value = await fetchStatus()
  } catch (err) {
    status.value = null // an unread status is not "no data yet"
    error.value = autobotApiErrorMessage(err, t(`${NS}.loadFailed`))
    logger.error('Failed to load pricing refresh status', err)
  } finally {
    loading.value = false
  }
}

async function doRefresh(): Promise<void> {
  refreshing.value = true
  error.value = ''
  try {
    lastSummary.value = await refreshNow()
    await load()
  } catch (err) {
    error.value = autobotApiErrorMessage(err, t(`${NS}.refreshFailed`))
    logger.error('Failed to refresh pricing', err)
  } finally {
    refreshing.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="p-6 space-y-4">
    <div class="flex items-center justify-between gap-4">
      <div>
        <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.pricing.title') }}</h2>
        <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.pricing.subtitle') }}</p>
      </div>
      <BaseButton size="sm" :disabled="refreshing" data-testid="pricing-refresh" @click="doRefresh">
        {{ $t('settings.pricing.refreshNow') }}
      </BaseButton>
    </div>

    <BaseAlert v-if="error" variant="error" :message="error" data-testid="pricing-failed" />
    <BaseAlert
      v-if="lastSummary"
      variant="info"
      :message="$t('settings.pricing.refreshSummary', { written: lastSummary.written ?? 0, indexed: lastSummary.indexed ?? 0 })"
    />

    <div v-if="loading" class="flex items-center gap-2 text-sm text-autobot-text-tertiary">
      <BaseSpinner /> {{ $t('settings.pricing.loading') }}
    </div>
    <EmptyState v-else-if="status && !providers.length" :title="$t('settings.pricing.empty')" />
    <div v-else class="grid gap-4 grid-cols-1 md:grid-cols-3">
      <BaseCard v-for="[provider, entry] in providers" :key="provider" :title="provider">
        <template #actions>
          <BaseBadge :variant="entry.success ? 'success' : 'error'" size="sm">
            {{ entry.success ? $t('settings.pricing.statusOk') : $t('settings.pricing.statusFailed') }}
          </BaseBadge>
        </template>
        <dl class="text-sm space-y-1">
          <div class="flex justify-between gap-2">
            <dt class="text-autobot-text-tertiary">{{ $t('settings.pricing.lastRefresh') }}</dt>
            <dd class="text-autobot-text-secondary">{{ formatTime(entry.last_refresh_at) }}</dd>
          </div>
          <div class="flex justify-between gap-2">
            <dt class="text-autobot-text-tertiary">{{ $t('settings.pricing.lastAttempt') }}</dt>
            <dd class="text-autobot-text-secondary">{{ formatTime(entry.last_attempt_at) }}</dd>
          </div>
          <div class="flex justify-between gap-2">
            <dt class="text-autobot-text-tertiary">{{ $t('settings.pricing.modelCount') }}</dt>
            <dd class="text-autobot-text-secondary">{{ entry.model_count }}</dd>
          </div>
        </dl>
      </BaseCard>
    </div>

    <PricingOverrideCard />
  </div>
</template>
