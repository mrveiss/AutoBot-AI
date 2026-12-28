// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert, BaseButton, BaseSwitch, formatBytes, isHttpError } from '@autobot/ui'
/**
 * CacheSettings - Cache Management Component
 *
 * Migrated from main AutoBot frontend for Issue #729.
 * Provides cache configuration, Redis database management, and cache statistics.
 */

import { ref, reactive, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  useAutobotApi,
  autobotApiErrorMessage,
  type CacheConfig,
  type CacheStats,
} from '@/composables/useAutobotApi'

const { t } = useI18n()
const api = useAutobotApi()

// State
const loading = ref(false)
const saving = ref(false)
const clearing = ref(false)
const error = ref<string | null>(null)
const success = ref<string | null>(null)
const cacheApiAvailable = ref(false)

// Cache configuration
const cacheConfig = reactive<CacheConfig>({
  enabled: true,
  ttl_seconds: 3600,
  max_size_mb: 100,
  eviction_policy: 'lru',
})

// Cache statistics
const cacheStats = ref<CacheStats | null>(null)

// Redis database info
interface RedisDbInfo {
  database: number
  key_count: number
  memory_usage: string
  connected: boolean
}

const redisStats = ref<Record<string, RedisDbInfo>>({})

// Computed
const hitRate = computed(() => {
  if (!cacheStats.value) return 0
  const total = cacheStats.value.hits + cacheStats.value.misses
  if (total === 0) return 0
  return (cacheStats.value.hits / total) * 100
})

// HTTP status -> specific localized cause; any other status keeps the generic message.
const CACHE_ERROR_KEYS: Record<number, string> = {
  403: 'errorForbidden',
  503: 'errorUnavailable',
}
// 400 means "unsupported cache type" only for POST /cache/clear/{cache_type}.
const CLEAR_ERROR_KEYS: Record<number, string> = { ...CACHE_ERROR_KEYS, 400: 'errorUnsupportedType' }

function cacheErrorMessage(e: unknown, fallbackKey: string, keys = CACHE_ERROR_KEYS): string {
  const specific = isHttpError(e) ? keys[e.status] : undefined
  return t(`settings.admin.cacheSettings.${specific ?? fallbackKey}`)
}

// Methods - API returns data directly, not wrapped in response (Issue #729)
async function checkCacheApiAvailability(): Promise<void> {
  try {
    await api.getCacheStats()
    cacheApiAvailable.value = true
  } catch {
    cacheApiAvailable.value = false
  }
}

async function fetchCacheConfig(): Promise<void> {
  loading.value = true
  error.value = null

  try {
    const config = await api.getCacheConfig()
    if (config) {
      Object.assign(cacheConfig, config)
    }
  } catch {
    // Cache API may not be available
    cacheApiAvailable.value = false
  } finally {
    loading.value = false
  }
}

async function fetchCacheStats(): Promise<void> {
  try {
    const stats = await api.getCacheStats()
    cacheStats.value = stats

    // Extract Redis stats if available
    const statsAny = stats as unknown as Record<string, unknown>
    if (statsAny?.redis_databases) {
      redisStats.value = statsAny.redis_databases as Record<string, RedisDbInfo>
    }
  } catch {
    // Silently fail - stats may not be available
  }
}

async function saveCacheConfig(): Promise<void> {
  saving.value = true
  error.value = null

  try {
    await api.updateCacheConfig(cacheConfig)
    success.value = t('settings.admin.cacheSettings.configurationSaved')
    setTimeout(() => { success.value = null }, 3000)
  } catch (e) {
    error.value = cacheErrorMessage(e, 'failedToSaveCacheConfiguration')
  } finally {
    saving.value = false
  }
}

async function clearCache(type: string): Promise<void> {
  if (!confirm(t('settings.admin.cacheSettings.confirmClearCache', { type }))) return

  clearing.value = true
  error.value = null

  try {
    await api.clearCache(type)
    success.value = t('settings.admin.cacheSettings.cacheCleared', { type: formatCacheType(type) })
    await fetchCacheStats()
    setTimeout(() => { success.value = null }, 3000)
  } catch (e) {
    // The backend detail is English; show the localized text instead.
    error.value = cacheErrorMessage(e, 'failedToClearCache', CLEAR_ERROR_KEYS)
  } finally {
    clearing.value = false
  }
}

async function clearRedisCache(database: string): Promise<void> {
  if (!confirm(t('settings.admin.cacheSettings.confirmClearRedisDatabase', { database }))) return

  clearing.value = true
  error.value = null

  try {
    // #13079: the raw `fetch` this replaced never inspected `response.ok`, so
    // a rejected or failed clear still reported success. The client rejects on
    // a non-2xx, so the operator now sees the real outcome.
    await api.clearRedisDatabase(database)
    success.value = t('settings.admin.cacheSettings.redisDatabaseCleared', { database })
    await fetchCacheStats()
    setTimeout(() => { success.value = null }, 3000)
  } catch (e) {
    error.value = autobotApiErrorMessage(e, t('settings.admin.cacheSettings.failedToClearRedisDatabase'))
  } finally {
    clearing.value = false
  }
}

async function warmupCaches(): Promise<void> {
  clearing.value = true
  error.value = null

  try {
    const result = await api.warmupCache()
    if (result.status === 'success') {
      success.value = t('settings.admin.cacheSettings.warmupCompleted')
      setTimeout(() => { success.value = null }, 3000)
    } else {
      const warmed = result.warmed_caches ?? []
      error.value = t('settings.admin.cacheSettings.warmupPartial', {
        warmed: warmed.filter((w) => w.status === 'warmed').length,
        total: warmed.length,
      })
    }
    await fetchCacheStats()
  } catch (e) {
    // 503 (nothing warmed) carries backend English in its detail; show the localized text instead.
    error.value = cacheErrorMessage(e, 'failedToWarmUpCaches')
  } finally {
    clearing.value = false
  }
}

function formatCacheType(type: string): string {
  return type.charAt(0).toUpperCase() + type.slice(1)
}

function formatDbName(name: string): string {
  return name.charAt(0).toUpperCase() + name.slice(1)
}

// Initialize
onMounted(async () => {
  await checkCacheApiAvailability()
  if (cacheApiAvailable.value) {
    await Promise.all([
      fetchCacheConfig(),
      fetchCacheStats(),
    ])
  }
})
</script>

<template>
  <div class="p-6 space-y-6">
    <!-- Messages -->
    <BaseAlert v-if="error" variant="error" :message="error" dismissible :dismiss-label="$t('settings.admin.cacheSettings.dismissError')" @dismiss="error = null" />

    <BaseAlert v-if="success" variant="success" :message="success" />

    <!-- Cache API Unavailable Warning -->
    <BaseAlert
      v-if="!cacheApiAvailable && !loading"
      variant="warning"
      :title="$t('settings.admin.cacheSettings.cacheAPIUnavailable')"
    >
      <p>{{ $t('settings.admin.cacheSettings.theCacheManagementAPI') }}</p>
      <p class="mt-2">{{ $t('settings.admin.cacheSettings.thisIsNormalWhen') }}</p>

      <!-- Alternative Info -->
      <div class="mt-4 space-y-2">
        <h4 class="font-medium">{{ $t('settings.admin.cacheSettings.alternativeCacheInformation') }}</h4>
        <ul class="list-disc list-inside space-y-1">
          <li>
            <strong>{{ $t('settings.admin.cacheSettings.browserCache') }}</strong> {{ $t('settings.admin.cacheSettings.yourBrowserIsStill') }}
          </li>
          <li>
            <strong>{{ $t('settings.admin.cacheSettings.redisCache') }}</strong> {{ $t('settings.admin.cacheSettings.redisDatabasesAreStill') }}
          </li>
        </ul>
      </div>
    </BaseAlert>

    <!-- Loading -->
    <div v-if="loading" class="flex items-center justify-center py-12">
      <svg class="animate-spin w-8 h-8 text-autobot-primary" fill="none" viewBox="0 0 24 24">
        <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
        <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
      </svg>
    </div>

    <template v-if="cacheApiAvailable && !loading">
      <!-- Cache Configuration -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <h2 class="text-lg font-semibold text-autobot-text-primary mb-4">{{ $t('settings.admin.cacheSettings.cacheConfiguration') }}</h2>

        <div class="space-y-4">
          <!-- Enable Caching -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.admin.cacheSettings.enableCaching') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.admin.cacheSettings.turnCachingOnOr') }}</p>
            </div>
            <BaseSwitch v-model="cacheConfig.enabled" :label="$t('settings.admin.cacheSettings.enableCaching')" />
          </div>

          <!-- Default TTL -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.admin.cacheSettings.defaultTTL') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.admin.cacheSettings.timeToLiveIn') }}</p>
            </div>
            <input
              v-model.number="cacheConfig.ttl_seconds"
              type="number"
              min="10"
              max="86400"
              class="w-32 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            />
          </div>

          <!-- Max Cache Size -->
          <div class="flex items-center justify-between pb-4 border-b border-autobot-border-subtle">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.admin.cacheSettings.maxCacheSize') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.admin.cacheSettings.maximumSizeInMB') }}</p>
            </div>
            <input
              v-model.number="cacheConfig.max_size_mb"
              type="number"
              min="10"
              max="1000"
              class="w-32 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            />
          </div>

          <!-- Eviction Policy -->
          <div class="flex items-center justify-between">
            <div>
              <label class="block text-sm font-medium text-autobot-text-primary">{{ $t('settings.admin.cacheSettings.evictionPolicy') }}</label>
              <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.admin.cacheSettings.howToRemoveItems') }}</p>
            </div>
            <select
              v-model="cacheConfig.eviction_policy"
              class="w-40 px-3 py-2 border border-autobot-border-strong rounded-lg focus:ring-2 focus:ring-autobot-primary"
            >
              <option value="lru">{{ $t('settings.admin.cacheSettings.lRULeastRecentlyUsed') }}</option>
              <option value="lfu">{{ $t('settings.admin.cacheSettings.lFULeastFrequentlyUsed') }}</option>
              <option value="fifo">{{ $t('settings.admin.cacheSettings.fIFOFirstInFirst') }}</option>
            </select>
          </div>
        </div>

        <div class="mt-6 flex justify-end">
          <BaseButton :disabled="saving" :loading="saving" @click="saveCacheConfig">
            <template #icon-left>
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 13l4 4L19 7" />
              </svg>
            </template>
            {{ $t('settings.admin.cacheSettings.saveConfiguration') }}
          </BaseButton>
        </div>
      </div>

      <!-- Cache Statistics -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
        <div class="flex items-center justify-between mb-4">
          <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.admin.cacheSettings.cacheStatistics') }}</h2>
          <button
            @click="fetchCacheStats"
            class="px-3 py-1.5 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active flex items-center gap-2 text-sm"
          >
            <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
            </svg>
            {{ $t('settings.admin.cacheSettings.refresh') }}
          </button>
        </div>

        <div v-if="cacheStats" class="grid grid-cols-2 md:grid-cols-4 gap-4">
          <div class="p-4 bg-autobot-bg-secondary rounded-lg">
            <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.admin.cacheSettings.totalEntries') }}</p>
            <p class="text-2xl font-semibold text-autobot-text-primary">{{ cacheStats.entries || 0 }}</p>
          </div>
          <div class="p-4 bg-autobot-bg-secondary rounded-lg">
            <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.admin.cacheSettings.cacheSize') }}</p>
            <p class="text-2xl font-semibold text-autobot-text-primary">{{ formatBytes((cacheStats.size_mb || 0) * 1024 * 1024, { units: ['B', 'KB', 'MB', 'GB'], zeroText: t('common.zeroSize') }) }}</p>
          </div>
          <div class="p-4 bg-autobot-bg-secondary rounded-lg">
            <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.admin.cacheSettings.hitRate') }}</p>
            <p class="text-2xl font-semibold" :class="hitRate >= 80 ? 'text-autobot-success' : hitRate >= 50 ? 'text-autobot-warning' : 'text-autobot-error'">
              {{ hitRate.toFixed(1) }}%
            </p>
          </div>
          <div class="p-4 bg-autobot-bg-secondary rounded-lg">
            <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.admin.cacheSettings.cacheHits') }}</p>
            <p class="text-2xl font-semibold text-autobot-primary">{{ cacheStats.hits || 0 }}</p>
          </div>
        </div>

        <div v-else class="text-center py-8 text-autobot-text-tertiary">
          {{ $t('settings.admin.cacheSettings.noStatisticsAvailable') }}
        </div>
      </div>

      <!-- Redis Database Caches -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border overflow-hidden">
        <div class="p-4 bg-autobot-bg-secondary border-b border-autobot-border">
          <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.admin.cacheSettings.redisDatabaseCaches') }}</h2>
        </div>

        <div class="p-6">
          <div v-if="Object.keys(redisStats).length > 0" class="grid md:grid-cols-2 gap-4">
            <div
              v-for="(dbInfo, dbName) in redisStats"
              :key="dbName"
              class="flex items-center justify-between p-4 bg-autobot-bg-secondary rounded-lg border border-autobot-border"
            >
              <div>
                <h3 class="font-medium text-autobot-text-primary">
                  {{ $t('settings.cache.databaseLabel', { name: formatDbName(String(dbName)), db: dbInfo.database }) }}
                </h3>
                <div class="flex items-center gap-3 mt-2 text-sm">
                  <span class="text-autobot-text-secondary">{{ $t('settings.admin.cacheSettings.value0Keys', { value0: dbInfo.key_count || 0 }) }}</span>
                  <span class="text-autobot-text-tertiary">|</span>
                  <span class="text-autobot-text-secondary">{{ dbInfo.memory_usage || '0B' }}</span>
                  <span
                    :class="[
                      'px-2 py-0.5 rounded-full text-xs font-medium',
                      dbInfo.connected ? 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg' : 'bg-autobot-pill-bad-bg text-autobot-pill-bad-fg',
                    ]"
                  >
                    {{ dbInfo.connected ? $t('settings.admin.cacheSettings.connected') : $t('settings.admin.cacheSettings.disconnected') }}
                  </span>
                </div>
              </div>
              <button
                @click="clearRedisCache(String(dbName))"
                :disabled="clearing || !dbInfo.connected"
                class="px-3 py-1.5 bg-autobot-error-solid text-(--text-on-error) rounded-lg hover:bg-(--color-error-solid-hover) disabled:opacity-50 text-sm flex items-center gap-1"
              >
                <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
                </svg>
                {{ $t('settings.admin.cacheSettings.clear') }}
              </button>
            </div>
          </div>

          <div v-else class="text-center py-8 text-autobot-text-tertiary">
            {{ $t('settings.admin.cacheSettings.noRedisDatabasesAvailable') }}
          </div>

          <!-- Clear All Redis -->
          <div class="mt-4 pt-4 border-t border-autobot-border text-center">
            <button
              @click="clearRedisCache('all')"
              :disabled="clearing"
              class="px-4 py-2 bg-autobot-error-solid text-(--text-on-error) rounded-lg hover:bg-(--color-error-solid-hover) disabled:opacity-50 flex items-center gap-2 mx-auto"
            >
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 7v10c0 2.21 3.582 4 8 4s8-1.79 8-4V7M4 7c0 2.21 3.582 4 8 4s8-1.79 8-4M4 7c0-2.21 3.582-4 8-4s8 1.79 8 4" />
              </svg>
              {{ $t('settings.admin.cacheSettings.clearAllRedisDatabases') }}
            </button>
          </div>
        </div>
      </div>

      <!-- Application Caches -->
      <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border overflow-hidden">
        <div class="p-4 bg-autobot-bg-secondary border-b border-autobot-border">
          <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.admin.cacheSettings.applicationCaches') }}</h2>
        </div>

        <div class="p-6">
          <div class="flex flex-wrap gap-3">
            <button
              @click="clearCache('knowledge')"
              :disabled="clearing"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 flex items-center gap-2"
            >
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9.663 17h4.673M12 3v1m6.364 1.636l-.707.707M21 12h-1M4 12H3m3.343-5.657l-.707-.707m2.828 9.9a5 5 0 117.072 0l-.548.547A3.374 3.374 0 0014 18.469V19a2 2 0 11-4 0v-.531c0-.895-.356-1.754-.988-2.386l-.548-.547z" />
              </svg>
              {{ $t('settings.admin.cacheSettings.clearKnowledgeCache') }}
            </button>

            <button
              @click="clearCache('llm')"
              :disabled="clearing"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary hover:bg-autobot-primary-hover rounded-lg disabled:opacity-50 flex items-center gap-2"
            >
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z" />
              </svg>
              {{ $t('settings.admin.cacheSettings.clearLLMCache') }}
            </button>

            <button
              @click="clearCache('config')"
              :disabled="clearing"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary hover:bg-autobot-primary-hover rounded-lg disabled:opacity-50 flex items-center gap-2"
            >
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" />
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
              </svg>
              {{ $t('settings.admin.cacheSettings.clearConfigCache') }}
            </button>
          </div>

          <!-- Cache Actions -->
          <div class="mt-6 pt-4 border-t border-autobot-border flex gap-3">
            <button
              @click="fetchCacheStats"
              class="px-4 py-2 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active flex items-center gap-2"
            >
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
              </svg>
              {{ $t('settings.admin.cacheSettings.refreshStats') }}
            </button>
            <button
              @click="warmupCaches"
              :disabled="clearing"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 flex items-center gap-2"
            >
              <svg v-if="clearing" class="w-4 h-4 animate-spin" fill="none" viewBox="0 0 24 24">
                <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
                <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
              </svg>
              <svg v-else class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M17.657 18.657A8 8 0 016.343 7.343S7 9 9 10c0-2 .5-5 2.986-7C14 5 16.09 5.777 17.656 7.343A7.975 7.975 0 0120 13a7.975 7.975 0 01-2.343 5.657z" />
              </svg>
              {{ $t('settings.admin.cacheSettings.warmUpCaches') }}
            </button>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>
