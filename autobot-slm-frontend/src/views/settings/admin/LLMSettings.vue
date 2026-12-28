// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert } from '@autobot/ui'
/**
 * LLMSettings - LLM Provider Configuration (#2371)
 *
 * Admin-only page for managing LLM provider configuration.
 * Config is stored on SLM and pushed to fleet nodes via Ansible.
 */

import { ref, reactive, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  useLlmConfigApi,
  type SlmLLMConfig,
  type LLMProviderConfig,
  type LLMTestResponse,
} from '@/composables/useLlmConfigApi'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import ssotConfig from '@/config/ssot-config'

const { t } = useI18n()
const api = useLlmConfigApi()

const loading = ref(false)
const saving = ref(false)
const applying = ref(false)
const error = ref<string | null>(null)
const success = ref<string | null>(null)
const testResult = ref<LLMTestResponse | null>(null)

const activeTab = ref<'providers' | 'server' | 'models'>('providers')

const config = reactive<SlmLLMConfig>({
  active_provider: 'ollama',
  providers: [],
  ollama_host: '0.0.0.0',
  ollama_port: ssotConfig.port.ollama,
  gpu_models: [],
  cpu_models: [],
  max_loaded_models: 5,
  num_parallel: 4,
  keep_alive: '10m',
  flash_attention: true,
  kv_cache_type: 'q8_0',
})

const showAddProvider = ref(false)
const newProvider = reactive<LLMProviderConfig>({
  name: '',
  enabled: false,
  api_key: '',
  endpoint: '',
  model: '',
  temperature: 0.7,
  max_tokens: 2048,
  api_key_set: false,
})

const newGpuModel = ref('')
const newCpuModel = ref('')
const hasUnsavedChanges = ref(false)

function markDirty() {
  hasUnsavedChanges.value = true
}

function showSuccessMsg(msg: string) {
  success.value = msg
  setTimeout(() => { success.value = null }, 3000)
}

async function fetchConfig(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    const resp = await api.getConfig()
    Object.assign(config, resp.config)
    hasUnsavedChanges.value = false
  } catch (e: unknown) {
    error.value = autobotApiErrorMessage(e, t('settings.admin.lLMSettings.failedToLoadLlmConfig'))
  } finally {
    loading.value = false
  }
}

async function saveConfig(): Promise<void> {
  saving.value = true
  error.value = null
  try {
    const resp = await api.saveConfig({ ...config })
    Object.assign(config, resp.config)
    hasUnsavedChanges.value = false
    showSuccessMsg(t('settings.admin.lLMSettings.configurationSaved'))
  } catch (e: unknown) {
    error.value = autobotApiErrorMessage(e, t('settings.admin.lLMSettings.failedToSaveLlmConfig'))
  } finally {
    saving.value = false
  }
}

async function testProvider(provider: LLMProviderConfig): Promise<void> {
  testResult.value = null
  error.value = null
  try {
    testResult.value = await api.testConnection({
      provider: provider.name,
      endpoint: provider.endpoint,
      api_key: provider.api_key,
      model: provider.model,
    })
  } catch (e: unknown) {
    error.value = autobotApiErrorMessage(e, t('settings.admin.lLMSettings.connectionTestFailed'))
  }
}

async function applyToFleet(): Promise<void> {
  if (hasUnsavedChanges.value) {
    error.value = t('settings.admin.lLMSettings.saveConfigurationBeforeApplyingToFleet')
    return
  }
  applying.value = true
  error.value = null
  try {
    const resp = await api.applyToFleet()
    if (resp.success) {
      showSuccessMsg(t('settings.admin.lLMSettings.configApplied', { count: resp.node_count }))
    } else {
      error.value = resp.message || t('settings.admin.lLMSettings.applyFailed')
    }
  } catch (e: unknown) {
    error.value = autobotApiErrorMessage(e, t('settings.admin.lLMSettings.failedToApplyConfigToFleet'))
  } finally {
    applying.value = false
  }
}

function addProvider(): void {
  if (!newProvider.name) return
  config.providers.push({ ...newProvider })
  newProvider.name = ''
  newProvider.enabled = false
  newProvider.api_key = ''
  newProvider.endpoint = ''
  newProvider.model = ''
  newProvider.temperature = 0.7
  newProvider.max_tokens = 2048
  showAddProvider.value = false
  markDirty()
}

function keyStatus(provider: LLMProviderConfig): string {
  if (provider.api_key) return t('settings.admin.lLMSettings.keyUnsaved')
  return provider.api_key_set
    ? t('settings.admin.lLMSettings.keyStored')
    : t('settings.admin.lLMSettings.keyNotSet')
}

function removeProvider(index: number): void {
  const name = config.providers[index]?.name
  if (!confirm(t('settings.admin.lLMSettings.removeProvider', { name }))) return
  config.providers.splice(index, 1)
  markDirty()
}

function toggleProvider(index: number): void {
  config.providers[index].enabled = !config.providers[index].enabled
  markDirty()
}

function setActiveProvider(name: string): void {
  config.active_provider = name
  markDirty()
}

function addModel(type: 'gpu' | 'cpu'): void {
  if (type === 'gpu' && newGpuModel.value) {
    config.gpu_models.push(newGpuModel.value)
    newGpuModel.value = ''
    markDirty()
  } else if (type === 'cpu' && newCpuModel.value) {
    config.cpu_models.push(newCpuModel.value)
    newCpuModel.value = ''
    markDirty()
  }
}

function removeModel(type: 'gpu' | 'cpu', index: number): void {
  if (type === 'gpu') {
    config.gpu_models.splice(index, 1)
  } else {
    config.cpu_models.splice(index, 1)
  }
  markDirty()
}

onMounted(fetchConfig)
</script>

<template>
  <div class="p-6 space-y-6">
    <!-- Messages -->
    <BaseAlert v-if="error" variant="error" :message="error" dismissible :dismiss-label="$t('settings.admin.lLMSettings.dismissError')" @dismiss="error = null" />

    <BaseAlert v-if="success" variant="success" :message="success" />

    <!-- Test Result Banner -->
    <BaseAlert
      v-if="testResult"
      :variant="testResult.success ? 'success' : 'error'"
      dismissible
      :dismiss-label="$t('settings.admin.lLMSettings.dismiss')"
      @dismiss="testResult = null"
    >
      <span class="font-medium">{{ testResult.provider }}:</span>
      {{ testResult.message }}
      <span v-if="testResult.latency_ms" class="text-sm opacity-75">
        {{ $t('settings.llm.latencyMs', { ms: testResult.latency_ms }) }}
      </span>
    </BaseAlert>

    <!-- Header -->
    <div class="flex items-center justify-between">
      <div>
        <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.admin.lLMSettings.lLMConfiguration') }}</h2>
        <p class="text-sm text-autobot-text-tertiary mt-1">
          {{ $t('settings.admin.lLMSettings.manageLLMProvidersModels') }}
        </p>
      </div>
      <div class="flex items-center gap-3">
        <span v-if="hasUnsavedChanges" class="text-sm text-autobot-warning font-medium">{{ $t('settings.admin.lLMSettings.unsavedChanges') }}</span>
        <button
          :disabled="!hasUnsavedChanges || saving"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed transition-colors text-sm font-medium"
          @click="saveConfig"
        >
          {{ saving ? $t('settings.admin.lLMSettings.saving') : $t('settings.admin.lLMSettings.save') }}
        </button>
        <button
          :disabled="hasUnsavedChanges || applying"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed transition-colors text-sm font-medium"
          @click="applyToFleet"
        >
          {{ applying ? $t('settings.admin.lLMSettings.applying') : $t('settings.admin.lLMSettings.applyToFleet') }}
        </button>
        <button
          :disabled="loading"
          class="px-3 py-2 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active disabled:opacity-50 transition-colors text-sm"
          @click="fetchConfig"
        >
          <svg :class="['w-4 h-4', { 'animate-spin': loading }]" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
              d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
          </svg>
        </button>
      </div>
    </div>

    <!-- Tabs -->
    <div class="border-b border-autobot-border">
      <nav class="-mb-px flex space-x-8">
        <button
          v-for="tab in [
            { id: 'providers', label: $t('settings.admin.lLMSettings.providersTab') },
            { id: 'server', label: $t('settings.admin.lLMSettings.serverSettingsTab') },
            { id: 'models', label: $t('settings.admin.lLMSettings.modelsTab') },
          ]"
          :key="tab.id"
          @click="activeTab = tab.id as 'providers' | 'server' | 'models'"
          :class="[
            'py-3 px-1 border-b-2 font-medium text-sm transition-colors',
            activeTab === tab.id
              ? 'border-autobot-primary text-autobot-text-link'
              : 'border-transparent text-autobot-text-tertiary hover:text-autobot-text-secondary hover:border-autobot-border-strong'
          ]"
        >
          {{ tab.label }}
        </button>
      </nav>
    </div>

    <!-- Loading -->
    <div v-if="loading" class="flex items-center justify-center py-12">
      <div class="animate-spin rounded-full h-8 w-8 border-b-2 border-autobot-primary"></div>
    </div>

    <!-- Providers Tab -->
    <div v-else-if="activeTab === 'providers'" class="space-y-4">
      <BaseAlert variant="info" :icon="false">
        <div class="flex items-center gap-2">
          <span class="text-sm font-medium">{{ $t('settings.admin.lLMSettings.activeProvider') }}</span>
          <span class="text-sm font-mono">{{ config.active_provider }}</span>
        </div>
      </BaseAlert>

      <div class="flex justify-end">
        <button
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors text-sm font-medium"
          @click="showAddProvider = !showAddProvider"
        >
          {{ showAddProvider ? $t('settings.admin.lLMSettings.cancel') : $t('settings.admin.lLMSettings.addProvider') }}
        </button>
      </div>

      <div v-if="showAddProvider" class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-5 space-y-4">
        <h3 class="font-medium text-autobot-text-primary">{{ $t('settings.admin.lLMSettings.newProvider') }}</h3>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.lLMSettings.name') }}</label>
            <input v-model="newProvider.name" type="text" :placeholder="$t('settings.admin.lLMSettings.eGOllamaOpenaiAnthropic')"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm" />
          </div>
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.lLMSettings.model') }}</label>
            <input v-model="newProvider.model" type="text" :placeholder="$t('settings.admin.lLMSettings.eGMistral7bInstruct')"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm" />
          </div>
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.lLMSettings.endpoint') }}</label>
            <input v-model="newProvider.endpoint" type="url" :placeholder="$t('settings.admin.lLMSettings.httpsApiExampleComV1')"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm" />
          </div>
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.lLMSettings.aPIKey') }}</label>
            <input v-model="newProvider.api_key" type="password" :placeholder="$t('settings.admin.lLMSettings.aPIKeyEncryptedAtRest')"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm font-mono" />
          </div>
        </div>
        <div class="flex justify-end">
          <button :disabled="!newProvider.name"
            class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed transition-colors text-sm font-medium"
            @click="addProvider">
            {{ $t('settings.admin.lLMSettings.addProvider') }}
          </button>
        </div>
      </div>

      <div v-if="config.providers.length === 0" class="text-center py-12 bg-autobot-bg-secondary rounded-lg border border-autobot-border">
        <svg class="mx-auto h-12 w-12 text-autobot-text-tertiary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
            d="M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z" />
        </svg>
        <h3 class="mt-2 text-sm font-medium text-autobot-text-primary">{{ $t('settings.admin.lLMSettings.noProvidersConfigured') }}</h3>
        <p class="mt-1 text-sm text-autobot-text-tertiary">{{ $t('settings.admin.lLMSettings.addAnLLMProvider') }}</p>
      </div>

      <div v-else class="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div v-for="(provider, idx) in config.providers" :key="provider.name"
          class="border rounded-lg p-4"
          :class="config.active_provider === provider.name ? 'border-autobot-primary-light bg-autobot-info-bg' : 'border-autobot-border bg-autobot-bg-secondary'">
          <div class="flex items-center justify-between mb-3">
            <div class="flex items-center gap-2">
              <span class="font-medium text-autobot-text-primary">{{ provider.name }}</span>
              <span v-if="config.active_provider === provider.name"
                class="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-autobot-pill-info-bg text-autobot-pill-info-fg">{{ $t('settings.admin.lLMSettings.active') }}</span>
              <span class="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium"
                :class="provider.enabled ? 'bg-autobot-pill-ok-bg text-autobot-pill-ok-fg' : 'bg-autobot-bg-tertiary text-autobot-text-secondary'">
                {{ provider.enabled ? $t('settings.admin.lLMSettings.enabled') : $t('settings.admin.lLMSettings.disabled') }}
              </span>
            </div>
            <button class="text-autobot-error hover:bg-autobot-pill-bad-bg hover:text-autobot-pill-bad-fg text-sm" @click="removeProvider(idx)">{{ $t('settings.admin.lLMSettings.remove') }}</button>
          </div>
          <div class="text-sm text-autobot-text-secondary space-y-1">
            <div v-if="provider.model"><span class="font-medium">{{ $t('settings.admin.lLMSettings.model1') }}</span> {{ provider.model }}</div>
            <div v-if="provider.endpoint"><span class="font-medium">{{ $t('settings.admin.lLMSettings.endpoint1') }}</span> {{ provider.endpoint }}</div>
            <div><span class="font-medium">{{ $t('settings.admin.lLMSettings.temperature') }}</span> {{ provider.temperature }}</div>
            <div><span class="font-medium">{{ $t('settings.admin.lLMSettings.keyStatusLabel') }}</span> {{ keyStatus(provider) }}</div>
          </div>
          <div class="flex items-center gap-2 mt-3 pt-3 border-t border-autobot-border-subtle">
            <button class="text-sm text-autobot-text-link hover:bg-autobot-pill-info-bg hover:text-autobot-pill-info-fg" @click="setActiveProvider(provider.name)">{{ $t('settings.admin.lLMSettings.setActive') }}</button>
            <button class="text-sm text-autobot-text-secondary hover:text-autobot-text-primary" @click="toggleProvider(idx)">
              {{ provider.enabled ? $t('settings.admin.lLMSettings.disable') : $t('settings.admin.lLMSettings.enable') }}
            </button>
            <button class="text-sm text-autobot-success hover:bg-autobot-pill-ok-bg hover:text-autobot-pill-ok-fg" @click="testProvider(provider)">{{ $t('settings.admin.lLMSettings.test') }}</button>
          </div>
        </div>
      </div>
    </div>

    <!-- Server Settings Tab -->
    <div v-else-if="activeTab === 'server'" class="space-y-6">
      <div class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6">
        <h3 class="text-sm font-semibold text-autobot-text-primary mb-4">{{ $t('settings.admin.lLMSettings.ollamaServer') }}</h3>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.lLMSettings.listenHost') }}</label>
            <input v-model="config.ollama_host" type="text"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm font-mono"
              @input="markDirty" />
          </div>
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.lLMSettings.port') }}</label>
            <input v-model.number="config.ollama_port" type="number"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm font-mono"
              @input="markDirty" />
          </div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6">
        <h3 class="text-sm font-semibold text-autobot-text-primary mb-4">{{ $t('settings.admin.lLMSettings.concurrency') }}</h3>
        <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.lLMSettings.maxLoadedModels') }}</label>
            <input v-model.number="config.max_loaded_models" type="number" min="1" max="20"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm"
              @input="markDirty" />
            <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.admin.lLMSettings.modelsKeptHotIn') }}</p>
          </div>
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.lLMSettings.parallelRequests') }}</label>
            <input v-model.number="config.num_parallel" type="number" min="1" max="16"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm"
              @input="markDirty" />
            <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.admin.lLMSettings.concurrentRequestsPerModel') }}</p>
          </div>
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.lLMSettings.keepAlive') }}</label>
            <input v-model="config.keep_alive" type="text" :placeholder="$t('settings.admin.lLMSettings.egTenMinutes')"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm font-mono"
              @input="markDirty" />
            <p class="text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.admin.lLMSettings.idleTimeoutBeforeUnloading') }}</p>
          </div>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6">
        <h3 class="text-sm font-semibold text-autobot-text-primary mb-4">{{ $t('settings.admin.lLMSettings.performance') }}</h3>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div class="flex items-center justify-between">
            <div>
              <label class="text-sm font-medium text-autobot-text-secondary">{{ $t('settings.admin.lLMSettings.flashAttention') }}</label>
              <p class="text-xs text-autobot-text-tertiary">{{ $t('settings.admin.lLMSettings.fasterAttentionComputation') }}</p>
            </div>
            <button
              @click="config.flash_attention = !config.flash_attention; markDirty()"
              :class="['relative inline-flex h-6 w-11 items-center rounded-full transition-colors',
                config.flash_attention ? 'bg-autobot-primary' : 'bg-autobot-border-strong']">
              <span :class="['inline-block h-4 w-4 transform rounded-full bg-autobot-bg-secondary transition-transform',
                config.flash_attention ? 'translate-x-6' : 'translate-x-1']" />
            </button>
          </div>
          <div>
            <label class="block text-sm font-medium text-autobot-text-secondary mb-1">{{ $t('settings.admin.lLMSettings.kVCacheType') }}</label>
            <select v-model="config.kv_cache_type"
              class="w-full px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm"
              @change="markDirty">
              <option value="q8_0">{{ $t('settings.admin.lLMSettings.q80QuantizedLess') }}</option>
              <option value="f16">{{ $t('settings.admin.lLMSettings.f16FullPrecision') }}</option>
              <option value="f32">{{ $t('settings.admin.lLMSettings.f32MaximumPrecision') }}</option>
            </select>
          </div>
        </div>
      </div>
    </div>

    <!-- Models Tab -->
    <div v-else-if="activeTab === 'models'" class="space-y-6">
      <div class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6">
        <div class="mb-4">
          <h3 class="text-sm font-semibold text-autobot-text-primary">{{ $t('settings.admin.lLMSettings.gPUModels') }}</h3>
          <p class="text-xs text-autobot-text-tertiary">{{ $t('settings.admin.lLMSettings.requireGPUForReasonable') }}</p>
        </div>
        <div class="flex gap-2 mb-3">
          <input v-model="newGpuModel" type="text" :placeholder="$t('settings.admin.lLMSettings.eGMistral7bInstruct')"
            class="flex-1 px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm font-mono"
            @keyup.enter="addModel('gpu')" />
          <button :disabled="!newGpuModel"
            class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-md hover:bg-autobot-primary-hover disabled:opacity-50 text-sm"
            @click="addModel('gpu')">{{ $t('settings.admin.lLMSettings.add') }}</button>
        </div>
        <div v-if="config.gpu_models.length === 0" class="text-sm text-autobot-text-tertiary py-4 text-center">{{ $t('settings.admin.lLMSettings.noGPUModelsConfigured') }}</div>
        <div v-else class="flex flex-wrap gap-2">
          <span v-for="(model, idx) in config.gpu_models" :key="model"
            class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-autobot-illus-2-tint border border-autobot-border-strong text-sm font-mono text-autobot-text-primary">
            {{ model }}
            <button class="text-autobot-text-primary" @click="removeModel('gpu', idx)">
              <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </span>
        </div>
      </div>

      <div class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6">
        <div class="mb-4">
          <h3 class="text-sm font-semibold text-autobot-text-primary">{{ $t('settings.admin.lLMSettings.cPUModels') }}</h3>
          <p class="text-xs text-autobot-text-tertiary">{{ $t('settings.admin.lLMSettings.lightweightModelsThatRun') }}</p>
        </div>
        <div class="flex gap-2 mb-3">
          <input v-model="newCpuModel" type="text" :placeholder="$t('settings.admin.lLMSettings.eGNomicEmbedText')"
            class="flex-1 px-3 py-2 border border-autobot-border-strong rounded-md focus:ring-autobot-focus focus:border-autobot-primary text-sm font-mono"
            @keyup.enter="addModel('cpu')" />
          <button :disabled="!newCpuModel"
            class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-md hover:bg-autobot-primary-hover disabled:opacity-50 text-sm"
            @click="addModel('cpu')">{{ $t('settings.admin.lLMSettings.add') }}</button>
        </div>
        <div v-if="config.cpu_models.length === 0" class="text-sm text-autobot-text-tertiary py-4 text-center">{{ $t('settings.admin.lLMSettings.noCPUModelsConfigured') }}</div>
        <div v-else class="flex flex-wrap gap-2">
          <span v-for="(model, idx) in config.cpu_models" :key="model"
            class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-autobot-illus-1-tint text-autobot-text-primary text-sm font-mono">
            {{ model }}
            <button class="text-autobot-text-link hover:bg-autobot-pill-info-bg hover:text-autobot-pill-info-fg" @click="removeModel('cpu', idx)">
              <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </span>
        </div>
      </div>
    </div>

    <BaseAlert
      variant="info"
      :title="$t('settings.admin.lLMSettings.aboutLLMConfiguration')"
      :message="$t('settings.admin.lLMSettings.changesSavedHereAre')"
    />
  </div>
</template>
