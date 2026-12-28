<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  Admin model-pricing panel (#16825) — the live pricing refresh backend
  (GH#6480, #16228, #16231) had no reachable GUI. Surfaces per-provider
  refresh freshness, a manual refresh trigger, and price override.
-->
<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseBadge } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import {
  useAdminPricingApi,
  type PricingStatusResponse,
  type RefreshSummary,
} from '@/composables/useAdminPricingApi'
import { createDateFormatter } from '@/utils/formatHelpers'

const { t } = useI18n()
const { fetchStatus, refreshNow, setOverride, deleteOverride } = useAdminPricingApi()

const loading = ref(false)
const refreshing = ref(false)
const error = ref<string | null>(null)
const status = ref<PricingStatusResponse>({})
const lastSummary = ref<RefreshSummary | null>(null)

const providers = computed(() => Object.entries(status.value))
const hasData = computed(() => providers.value.length > 0)

const formatTime = createDateFormatter({ emptyText: () => t('admin.pricing.never') })

async function load(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    status.value = await fetchStatus()
  } finally {
    loading.value = false
  }
}

async function doRefresh(): Promise<void> {
  refreshing.value = true
  error.value = null
  try {
    lastSummary.value = await refreshNow()
    await load()
  } catch (err) {
    error.value = err instanceof Error ? err.message : t('admin.pricing.refreshFailed')
  } finally {
    refreshing.value = false
  }
}

// Manual override form
const showOverrideForm = ref(false)
const overrideSaving = ref(false)
const overrideError = ref<string | null>(null)
const overrideForm = ref({
  provider: '',
  model: '',
  input_per_1m: 0,
  output_per_1m: 0,
  cache_read_per_1m: null as number | null,
  cache_write_per_1m: null as number | null,
  audio_input_per_1m: null as number | null,
  audio_output_per_1m: null as number | null,
  audio_cache_read_per_1m: null as number | null,
})

function resetOverrideForm(): void {
  overrideForm.value = {
    provider: '',
    model: '',
    input_per_1m: 0,
    output_per_1m: 0,
    cache_read_per_1m: null,
    cache_write_per_1m: null,
    audio_input_per_1m: null,
    audio_output_per_1m: null,
    audio_cache_read_per_1m: null,
  }
  overrideError.value = null
}

async function submitOverride(): Promise<void> {
  const { provider, model, ...prices } = overrideForm.value
  if (!provider.trim() || !model.trim()) {
    overrideError.value = t('admin.pricing.overrideRequired')
    return
  }
  overrideSaving.value = true
  overrideError.value = null
  try {
    // an emptied number field holds '', which means "not given", as null does
    const given = Object.fromEntries(Object.entries(prices).map(([k, v]) => [k, String(v) === '' ? null : v]))
    await setOverride(provider.trim(), model.trim(), given as typeof prices)
    showOverrideForm.value = false
    resetOverrideForm()
  } catch (err) {
    overrideError.value = err instanceof Error ? err.message : t('admin.pricing.overrideFailed')
  } finally {
    overrideSaving.value = false
  }
}

const removeProvider = ref('')
const removeModel = ref('')
const removing = ref(false)
const removeError = ref<string | null>(null)

async function submitRemoveOverride(): Promise<void> {
  if (!removeProvider.value.trim() || !removeModel.value.trim()) {
    removeError.value = t('admin.pricing.overrideRequired')
    return
  }
  removing.value = true
  removeError.value = null
  try {
    await deleteOverride(removeProvider.value.trim(), removeModel.value.trim())
    removeProvider.value = ''
    removeModel.value = ''
  } catch (err) {
    removeError.value = err instanceof Error ? err.message : t('admin.pricing.overrideFailed')
  } finally {
    removing.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="admin-pricing view-container">
    <div class="page-header">
      <div class="page-header-content">
        <h1 class="page-title">{{ t('admin.pricing.title') }}</h1>
        <p class="page-subtitle">{{ t('admin.pricing.subtitle') }}</p>
      </div>
      <div class="page-actions">
        <button class="btn-action-primary" :disabled="refreshing" @click="doRefresh">
          <Icon name="sync-alt" :spin="refreshing" />
          {{ t('admin.pricing.refreshNow') }}
        </button>
      </div>
    </div>

    <div class="admin-pricing-body">
      <div v-if="error" class="alert alert-error">
        <Icon name="exclamation-circle" />
        <span>{{ error }}</span>
      </div>

      <div v-if="lastSummary" class="alert alert-info">
        {{ t('admin.pricing.refreshSummary', { written: lastSummary.written ?? 0, indexed: lastSummary.indexed ?? 0 }) }}
      </div>

      <div v-if="loading" class="empty-state">
        <Icon name="sync-alt" :spin="true" class="empty-state-icon" />
        <p class="empty-state-desc">{{ t('admin.pricing.loading') }}</p>
      </div>
      <div v-else-if="!hasData" class="empty-state">
        <Icon name="dollar-sign" class="empty-state-icon" />
        <p class="empty-state-desc">{{ t('admin.pricing.empty') }}</p>
      </div>

      <div v-else class="provider-cards">
        <div v-for="[provider, s] in providers" :key="provider" class="card provider-card">
          <div class="card-header">
            <span class="provider-name">{{ provider }}</span>
            <BaseBadge :variant="s.success ? 'success' : 'error'" size="sm">
              {{ s.success ? t('admin.pricing.statusOk') : t('admin.pricing.statusFailed') }}
            </BaseBadge>
          </div>
          <dl class="card-body provider-meta">
            <div class="meta-row">
              <dt>{{ t('admin.pricing.lastRefresh') }}</dt>
              <dd>{{ formatTime(s.last_refresh_at) }}</dd>
            </div>
            <div class="meta-row">
              <dt>{{ t('admin.pricing.lastAttempt') }}</dt>
              <dd>{{ formatTime(s.last_attempt_at) }}</dd>
            </div>
            <div class="meta-row">
              <dt>{{ t('admin.pricing.modelCount') }}</dt>
              <dd>{{ s.model_count }}</dd>
            </div>
          </dl>
        </div>
      </div>

      <!-- Manual override -->
      <div class="card">
        <div class="section-header card-header">
          <h2 class="section-title">{{ t('admin.pricing.overrideTitle') }}</h2>
          <button class="btn-action-secondary" @click="showOverrideForm = !showOverrideForm">
            {{ showOverrideForm ? t('common.cancel') : t('admin.pricing.overrideAdd') }}
          </button>
        </div>
        <div class="card-body">
          <p class="section-subtitle">{{ t('admin.pricing.overrideSubtitle') }}</p>

          <form v-if="showOverrideForm" class="override-form" @submit.prevent="submitOverride">
            <div v-if="overrideError" class="alert alert-error">
              <Icon name="exclamation-circle" />
              <span>{{ overrideError }}</span>
            </div>
            <div class="field-row two-col">
              <div class="field-group">
                <label class="field-label">{{ t('admin.pricing.fieldProvider') }} <span class="required">*</span></label>
                <input v-model="overrideForm.provider" type="text" class="field-input" required />
              </div>
              <div class="field-group">
                <label class="field-label">{{ t('admin.pricing.fieldModel') }} <span class="required">*</span></label>
                <input v-model="overrideForm.model" type="text" class="field-input" required />
              </div>
            </div>
            <div class="field-row two-col">
              <div class="field-group">
                <label class="field-label">{{ t('admin.pricing.fieldInputPrice') }} <span class="required">*</span></label>
                <input v-model.number="overrideForm.input_per_1m" type="number" min="0.01" step="0.01" class="field-input" required />
              </div>
              <div class="field-group">
                <label class="field-label">{{ t('admin.pricing.fieldOutputPrice') }} <span class="required">*</span></label>
                <input v-model.number="overrideForm.output_per_1m" type="number" min="0.01" step="0.01" class="field-input" required />
              </div>
            </div>
            <div class="field-row two-col">
              <div class="field-group">
                <label class="field-label">{{ t('admin.pricing.fieldCacheReadPrice') }}</label>
                <input v-model.number="overrideForm.cache_read_per_1m" type="number" min="0" step="0.01" class="field-input" />
              </div>
              <div class="field-group">
                <label class="field-label">{{ t('admin.pricing.fieldCacheWritePrice') }}</label>
                <input v-model.number="overrideForm.cache_write_per_1m" type="number" min="0" step="0.01" class="field-input" />
              </div>
            </div>
            <div class="field-row two-col">
              <div class="field-group">
                <label class="field-label">{{ t('admin.pricing.fieldAudioInputPrice') }}</label>
                <input
                  v-model.number="overrideForm.audio_input_per_1m"
                  type="number"
                  min="0.01"
                  step="0.01"
                  class="field-input"
                />
              </div>
              <div class="field-group">
                <label class="field-label">{{ t('admin.pricing.fieldAudioOutputPrice') }}</label>
                <input
                  v-model.number="overrideForm.audio_output_per_1m"
                  type="number"
                  min="0.01"
                  step="0.01"
                  class="field-input"
                />
              </div>
            </div>
            <div class="field-row two-col">
              <div class="field-group">
                <label class="field-label">{{ t('admin.pricing.fieldAudioCachePrice') }}</label>
                <input
                  v-model.number="overrideForm.audio_cache_read_per_1m"
                  type="number"
                  min="0"
                  step="0.01"
                  class="field-input"
                />
              </div>
            </div>
            <p class="section-subtitle">{{ t('admin.pricing.realtimeRates') }}</p>
            <button type="submit" class="btn-action-primary" :disabled="overrideSaving">
              <Icon v-if="overrideSaving" name="sync-alt" :spin="true" />
              {{ t('admin.pricing.overrideSave') }}
            </button>
          </form>

          <form class="override-remove-form" @submit.prevent="submitRemoveOverride">
            <div v-if="removeError" class="alert alert-error">
              <Icon name="exclamation-circle" />
              <span>{{ removeError }}</span>
            </div>
            <label class="field-label">{{ t('admin.pricing.overrideRemove') }}</label>
            <div class="remove-row">
              <input v-model="removeProvider" type="text" class="field-input" :placeholder="t('admin.pricing.fieldProvider')" />
              <input v-model="removeModel" type="text" class="field-input" :placeholder="t('admin.pricing.fieldModel')" />
              <button type="submit" class="btn-action-danger" :disabled="removing">
                <Icon v-if="removing" name="sync-alt" :spin="true" />
                {{ t('common.delete') }}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
</template>

<!--
  No <style> block: every class this view uses (.admin-pricing/.admin-pricing-body/
  .provider-cards/.provider-card/.provider-name/.provider-meta/.meta-row/
  .override-form/.override-remove-form/.remove-row, plus page chrome, cards,
  alerts, the empty state, form fields and the three .btn-action-* variants)
  is defined in the shared autobot-frontend/src/assets/css/components.css
  (Issue #901, "Admin: Pricing" section) rather than here — one more
  component-local <style scoped> block was exactly what
  repo_tests/frontend_fragmentation_ratchet_test.py (#16875) exists to push
  back on.
-->
