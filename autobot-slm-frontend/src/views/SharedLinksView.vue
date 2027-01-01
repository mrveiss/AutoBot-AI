<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<!-- Author: mrveiss -->
<!--
  SharedLinksView — operator cross-user view of all active shared chat links
  (GH#8996, AC4). Migrated from the user frontend into the /slm operator console
  as the first slice of umbrella #10488 Workstream A.

  Read-only table listing every active, non-expired shared link with its owner,
  session, timestamps, and password-protection state. Calls the main AutoBot
  backend via useAutobotApi (nginx-proxied at /autobot-api -> backend /api).
-->
<template>
  <div class="p-6">
    <!-- Page header -->
    <div class="flex items-start justify-between mb-6">
      <div>
        <h2 class="text-2xl font-bold text-autobot-text-primary">
          {{ $t('sharedLinksView.title') }}
        </h2>
        <p class="text-sm text-autobot-text-tertiary mt-1">
          {{ $t('sharedLinksView.subtitle') }}
        </p>
      </div>
      <button
        type="button"
        class="inline-flex items-center gap-2 px-4 py-2 text-sm font-medium rounded-lg border border-autobot-border-strong text-autobot-text-secondary hover:bg-autobot-bg-hover disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
        :disabled="loading"
        @click="fetchLinks()"
      >
        <Icon name="refresh" size="sm" :spin="loading" />
        {{ $t('sharedLinksView.refresh') }}
      </button>
    </div>

    <!-- Error banner -->
    <div
      v-if="error"
      class="flex items-center gap-2 px-4 py-3 mb-4 rounded-lg bg-autobot-error/10 border border-autobot-error/30 text-autobot-error"
      role="alert"
    >
      <Icon name="exclamation-circle" class="flex-shrink-0" />
      <span class="flex-1">{{ error }}</span>
      <button
        type="button"
        class="p-1 hover:opacity-70 flex"
        :aria-label="$t('sharedLinksView.dismiss')"
        @click="error = null"
      >
        <Icon name="times" size="sm" />
      </button>
    </div>

    <!-- Loading state -->
    <div
      v-if="loading && links.length === 0"
      class="flex flex-col items-center gap-3 py-12 text-autobot-text-tertiary"
    >
      <Icon name="refresh" size="lg" spin />
      {{ $t('sharedLinksView.loading') }}
    </div>

    <!-- Empty state -->
    <div
      v-else-if="!loading && links.length === 0"
      class="flex flex-col items-center gap-3 py-12 text-autobot-text-tertiary"
    >
      <Icon name="link" size="xl" class="opacity-40" />
      <p>{{ $t('sharedLinksView.empty') }}</p>
    </div>

    <!-- Links table -->
    <div v-else class="overflow-hidden">
      <BaseTable
        :columns="columns"
        :rows="rows"
        :caption="$t('sharedLinksView.tableCaption')"
        size="compact"
      >
        <template #cell-session_id="{ value }">
          <code class="text-xs">{{ value }}</code>
        </template>
        <template #cell-has_password="{ value }">
          <BaseBadge size="sm" :variant="value ? 'success' : 'neutral'">
            {{ value ? $t('sharedLinksView.protected') : $t('sharedLinksView.open') }}
          </BaseBadge>
        </template>
        <template #footer>
          <p class="text-xs text-right">{{ $t('sharedLinksView.countHint', { count }) }}</p>
        </template>
      </BaseTable>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseBadge, BaseTable, type BaseTableColumn, createLogger, createDateFormatter, Icon } from '@autobot/ui'
import { useAutobotApi, type SharedLinkAdminItem } from '@/composables/useAutobotApi'

const logger = createLogger('SharedLinksView')
const { t } = useI18n()
const api = useAutobotApi()

const links = ref<SharedLinkAdminItem[]>([])
const count = ref(0)
const loading = ref(false)
const error = ref<string | null>(null)

// BaseTable rows are plain records; the API interface carries no index signature.
const rows = computed(() => links.value.map((link) => ({ ...link })))

const columns = computed<BaseTableColumn[]>(() => [
  { key: 'owner', label: t('sharedLinksView.colOwner') },
  { key: 'session_id', label: t('sharedLinksView.colSession') },
  { key: 'created_at', label: t('sharedLinksView.colCreated'), formatter: (v) => formatDate(String(v)) },
  {
    key: 'expires_at',
    label: t('sharedLinksView.colExpires'),
    formatter: (v) => (v ? formatDate(String(v)) : t('sharedLinksView.never')),
  },
  { key: 'has_password', label: t('sharedLinksView.colPassword') },
])

const formatDate = createDateFormatter()

async function fetchLinks(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    const response = await api.getSharedLinksAdmin()
    links.value = response.data?.links ?? []
    count.value = response.data?.count ?? links.value.length
  } catch (e) {
    error.value = e instanceof Error ? e.message : 'Failed to load shared links'
    logger.error('Failed to fetch shared links', e)
  } finally {
    loading.value = false
  }
}

onMounted(() => fetchLinks())
</script>
