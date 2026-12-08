<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * TlsSettingsTab - TLS/HTTPS enablement panel of SecurityView (Issue #164).
 * Presentational: SecurityView owns the state through useTlsSettings so the
 * selection survives tab switches exactly as before the split.
 */

import { computed } from 'vue'
import { BaseAlert } from '@autobot/ui'
import config from '@/config/ssot-config'
import type { TlsEnableResult, TlsServiceStatus } from './useTlsSettings'

const props = defineProps<{
  services: TlsServiceStatus[]
  selected: string[]
  deployCertsFirst: boolean
  enabling: boolean
  result: TlsEnableResult | null
}>()

const emit = defineEmits<{
  toggle: [serviceName: string]
  enable: []
  dismiss: []
  'update:deployCertsFirst': [value: boolean]
}>()

const deployFirst = computed({
  get: () => props.deployCertsFirst,
  set: (value: boolean) => emit('update:deployCertsFirst', value),
})
</script>

<template>
  <div role="tabpanel" :aria-label="$t('securityView.tLSSettings')">
    <!-- Header -->
    <div class="mb-6">
      <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('securityView.tLSHTTPSConfiguration') }}</h2>
      <p class="text-sm text-autobot-text-tertiary mt-1">{{ $t('securityView.enableTLSEncryptionForAutoBotServices') }}</p>
    </div>

    <!-- Result Alert -->
    <div
      v-if="result"
      :class="['mb-6 p-4 rounded-lg border', result.success ? 'bg-autobot-success-bg border-autobot-success-light' : 'bg-autobot-error-bg border-autobot-error-light']"
      :role="result.success ? 'status' : 'alert'"
    >
      <div class="flex items-start gap-3">
        <svg v-if="result.success" class="w-5 h-5 text-autobot-success mt-0.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
        </svg>
        <svg v-else class="w-5 h-5 text-autobot-error mt-0.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
        </svg>
        <div>
          <p :class="result.success ? 'text-autobot-success-hover' : 'text-autobot-error-hover'">
            {{ result.message }}
          </p>
          <details v-if="result.details" class="mt-2">
            <summary class="text-sm text-autobot-text-secondary cursor-pointer">{{ $t('securityView.showDetails') }}</summary>
            <pre class="mt-2 text-xs bg-autobot-bg-secondary p-3 rounded-sm border overflow-x-auto max-h-48">{{ result.details }}</pre>
          </details>
        </div>
        <button @click="emit('dismiss')" class="ml-auto text-autobot-text-tertiary hover:text-autobot-text-secondary" :aria-label="$t('securityView.dismissTLSResult')">
          <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>
      </div>
    </div>

    <!-- Services Selection -->
    <div class="card mb-6">
      <div class="px-6 py-4 border-b border-autobot-border">
        <h3 class="text-base font-semibold">{{ $t('securityView.selectServicesToEnableTLS') }}</h3>
      </div>
      <div class="p-6">
        <div class="space-y-4" role="group" :aria-label="$t('securityView.tLSServiceSelection')">
          <div
            v-for="service in services"
            :key="service.name"
            class="flex items-center justify-between p-4 rounded-lg border hover:bg-autobot-bg-hover cursor-pointer"
            :class="selected.includes(service.name) ? 'border-autobot-primary-light bg-autobot-primary-bg' : 'border-autobot-border'"
            @click="emit('toggle', service.name)"
          >
            <div class="flex items-center gap-4">
              <input
                type="checkbox"
                :checked="selected.includes(service.name)"
                class="h-5 w-5 text-autobot-primary rounded-sm border-autobot-border-strong focus:ring-autobot-primary"
                :aria-label="$t('securityView.enableTlsForService', { name: service.displayName })"
                @click.stop
                @change="emit('toggle', service.name)"
              />
              <div>
                <div class="flex items-center gap-2">
                  <span class="font-medium text-autobot-text-primary">{{ service.displayName }}</span>
                  <span
                    :class="[
                      'px-2 py-0.5 rounded-full text-xs',
                      service.enabled ? 'bg-autobot-success-bg text-autobot-success-hover' : 'bg-autobot-bg-tertiary text-autobot-text-secondary'
                    ]"
                  >
                    {{ service.enabled ? $t('securityView.tLSEnabled') : $t('securityView.hTTP') }}
                  </span>
                </div>
                <p class="text-sm text-autobot-text-tertiary mt-0.5">{{ service.description }}</p>
              </div>
            </div>
            <div class="text-right">
              <div class="text-sm font-mono text-autobot-text-secondary">{{ $t('securityView.portValue0', { value0: service.port }) }}</div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Options -->
    <div class="card mb-6">
      <div class="px-6 py-4 border-b border-autobot-border">
        <h3 class="text-base font-semibold">{{ $t('securityView.options') }}</h3>
      </div>
      <div class="p-6">
        <label class="flex items-center gap-3 cursor-pointer">
          <input
            v-model="deployFirst"
            type="checkbox"
            class="h-5 w-5 text-autobot-primary rounded-sm border-autobot-border-strong focus:ring-autobot-primary"
          />
          <div>
            <span class="font-medium text-autobot-text-primary">{{ $t('securityView.deployCertificatesFirst') }}</span>
            <p class="text-sm text-autobot-text-tertiary">{{ $t('securityView.distributeTLSCertificatesToNodesBefore') }}</p>
          </div>
        </label>
      </div>
    </div>

    <!-- Action Button -->
    <div class="flex justify-end">
      <button
        @click="emit('enable')"
        :disabled="enabling || selected.length === 0"
        :class="[
          'px-6 py-3 rounded-lg font-medium text-autobot-text-on-primary transition-colors flex items-center gap-2',
          enabling || selected.length === 0
            ? 'bg-autobot-dot-idle cursor-not-allowed'
            : 'bg-autobot-primary hover:bg-autobot-primary-hover'
        ]"
      >
        <svg v-if="enabling" class="animate-spin h-5 w-5" fill="none" viewBox="0 0 24 24" aria-hidden="true">
          <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
          <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
        </svg>
        <svg v-else class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z" />
        </svg>
        {{ enabling ? $t('securityView.enablingTLS') : `Enable TLS on ${selected.length} Service${selected.length !== 1 ? 's' : ''}` }}
      </button>
    </div>

    <!-- Help Section -->
    <BaseAlert variant="info" class="mt-8" :title="$t('securityView.whatHappensWhenYouEnableTLS')">
      <ul class="list-disc list-inside space-y-1">
        <li>{{ $t('securityView.tLSCertificatesAreDeployedToThe') }}</li>
        <li>{{ $t('securityView.serviceConfigurationsAreUpdatedToUse') }}</li>
        <li>{{ $t('securityView.servicesAreRestartedToApplyThe') }}</li>
        <li>{{ $t('securityView.frontendAccessibleAt', { port: config.port.tlsFrontend }) }}</li>
        <li>{{ $t('securityView.backendAccessibleAt', { port: config.port.tlsBackend }) }}</li>
        <li>{{ $t('securityView.redisWillAcceptTLSConnectionsOn', { value0: config.port.tlsRedis }) }}</li>
      </ul>
    </BaseAlert>
  </div>
</template>
