<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

/**
 * APISettings - API configuration display
 *
 * Shows API endpoint information and connection details.
 */

import { ref, computed } from 'vue'
import { BaseAlert } from '@autobot/ui'
import config, { getBackendUrl, getGrafanaUrl, getPrometheusUrl, getSlmApiBase } from '@/config/ssot-config'
import slmApiClient from '@/utils/ApiClient'

const testingConnection = ref(false)
const connectionStatus = ref<'unknown' | 'connected' | 'failed'>('unknown')
const connectionMessage = ref('')

// Issue #1000: Use full display URLs. #15761 — the fallback used to be
// authStore.getApiUrl(), which hard-returned '' in DEV and so diverged from
// getSlmApiBase() (the resolver every real request in this app now goes
// through). For display we need to resolve against window.location.origin.
const origin = typeof window !== 'undefined' ? window.location.origin : ''
const apiUrl = computed(() => origin || getSlmApiBase() || '(unavailable)')
const wsUrl = computed(() => `${config.wsBaseUrl}${getSlmApiBase()}/ws/events`)

async function testConnection(): Promise<void> {
  testingConnection.value = true
  connectionStatus.value = 'unknown'
  connectionMessage.value = ''

  try {
    const startTime = Date.now()
    // Migrated onto slmApiClient (#12420 Phase 2): rawRequest injects the SLM
    // bearer token and resolves the base URL, while returning the raw Response
    // so we can read response.ok/status exactly as before. Note: the WebSocket
    // URL below is a display-only ws:// builder with no client surface — left
    // untouched.
    const response = await slmApiClient.rawRequest('/health', { method: 'GET' })

    const responseTime = Date.now() - startTime

    if (response.ok) {
      connectionStatus.value = 'connected'
      connectionMessage.value = `Connected (${responseTime}ms)`
    } else {
      connectionStatus.value = 'failed'
      connectionMessage.value = `HTTP ${response.status}`
    }
  } catch (e) {
    connectionStatus.value = 'failed'
    connectionMessage.value = e instanceof Error ? e.message : 'Connection failed'
  } finally {
    testingConnection.value = false
  }
}

function copyToClipboard(text: string): void {
  navigator.clipboard.writeText(text)
}
</script>

<template>
  <div class="p-6">
    <!-- Connection Test Card -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 mb-6">
      <div class="flex items-center justify-between mb-4">
        <h2 class="text-lg font-semibold">{{ $t('settings.aPISettings.connectionStatus') }}</h2>
        <button
          @click="testConnection"
          :disabled="testingConnection"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 flex items-center gap-2"
        >
          <svg
            :class="['w-4 h-4', { 'animate-spin': testingConnection }]"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
          </svg>
          {{ $t('settings.aPISettings.testConnection') }}
        </button>
      </div>

      <BaseAlert
        v-if="connectionStatus !== 'unknown'"
        :variant="connectionStatus === 'connected' ? 'success' : 'error'"
        :message="connectionMessage"
      />
    </div>

    <!-- API Endpoints -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6 mb-6">
      <h2 class="text-lg font-semibold mb-6">{{ $t('settings.aPISettings.aPIEndpoints') }}</h2>

      <div class="space-y-4">
        <!-- Backend API -->
        <div class="flex items-center justify-between p-4 bg-autobot-bg-secondary rounded-lg">
          <div>
            <p class="font-medium text-autobot-text-primary">{{ $t('settings.aPISettings.backendAPI') }}</p>
            <p class="text-sm text-autobot-text-tertiary font-mono">{{ apiUrl }}</p>
          </div>
          <button
            @click="copyToClipboard(apiUrl)"
            class="p-2 text-autobot-text-tertiary hover:text-autobot-text-secondary hover:bg-autobot-bg-active rounded-sm"
            :title="$t('settings.aPISettings.copyToClipboard')"
          >
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z" />
            </svg>
          </button>
        </div>

        <!-- WebSocket -->
        <div class="flex items-center justify-between p-4 bg-autobot-bg-secondary rounded-lg">
          <div>
            <p class="font-medium text-autobot-text-primary">{{ $t('settings.aPISettings.webSocket') }}</p>
            <p class="text-sm text-autobot-text-tertiary font-mono">{{ wsUrl }}</p>
          </div>
          <button
            @click="copyToClipboard(wsUrl)"
            class="p-2 text-autobot-text-tertiary hover:text-autobot-text-secondary hover:bg-autobot-bg-active rounded-sm"
            :title="$t('settings.aPISettings.copyToClipboard')"
          >
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z" />
            </svg>
          </button>
        </div>

        <!-- Grafana -->
        <div class="flex items-center justify-between p-4 bg-autobot-bg-secondary rounded-lg">
          <div>
            <p class="font-medium text-autobot-text-primary">{{ $t('settings.aPISettings.grafanaProxied') }}</p>
            <p class="text-sm text-autobot-text-tertiary font-mono">{{ origin + getGrafanaUrl() }}</p>
          </div>
          <button
            @click="copyToClipboard(origin + getGrafanaUrl())"
            class="p-2 text-autobot-text-tertiary hover:text-autobot-text-secondary hover:bg-autobot-bg-active rounded-sm"
            :title="$t('settings.aPISettings.copyToClipboard')"
          >
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z" />
            </svg>
          </button>
        </div>

        <!-- Prometheus -->
        <div class="flex items-center justify-between p-4 bg-autobot-bg-secondary rounded-lg">
          <div>
            <p class="font-medium text-autobot-text-primary">{{ $t('settings.aPISettings.prometheusProxied') }}</p>
            <p class="text-sm text-autobot-text-tertiary font-mono">{{ origin + getPrometheusUrl() }}</p>
          </div>
          <button
            @click="copyToClipboard(origin + getPrometheusUrl())"
            class="p-2 text-autobot-text-tertiary hover:text-autobot-text-secondary hover:bg-autobot-bg-active rounded-sm"
            :title="$t('settings.aPISettings.copyToClipboard')"
          >
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z" />
            </svg>
          </button>
        </div>

        <!-- AutoBot Backend -->
        <div class="flex items-center justify-between p-4 bg-autobot-bg-secondary rounded-lg">
          <div>
            <p class="font-medium text-autobot-text-primary">{{ $t('settings.aPISettings.autoBotBackendProxied') }}</p>
            <p class="text-sm text-autobot-text-tertiary font-mono">{{ origin + getBackendUrl() }}</p>
          </div>
          <button
            @click="copyToClipboard(origin + getBackendUrl())"
            class="p-2 text-autobot-text-tertiary hover:text-autobot-text-secondary hover:bg-autobot-bg-active rounded-sm"
            :title="$t('settings.aPISettings.copyToClipboard')"
          >
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 16H6a2 2 0 01-2-2V6a2 2 0 012-2h8a2 2 0 012 2v2m-6 12h8a2 2 0 002-2v-8a2 2 0 00-2-2h-8a2 2 0 00-2 2v8a2 2 0 002 2z" />
            </svg>
          </button>
        </div>
      </div>
    </div>

    <!-- Configuration Reference -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border p-6">
      <h2 class="text-lg font-semibold mb-4">{{ $t('settings.aPISettings.configurationReference') }}</h2>
      <p class="text-sm text-autobot-text-tertiary mb-4">
        {{ $t('settings.aPISettings.theseSettingsAreDefined') }}
      </p>

      <div class="bg-autobot-bg-tertiary rounded-lg p-4 overflow-x-auto">
        <pre class="text-sm text-autobot-text-tertiary font-mono">
// src/config/ssot-config.ts
const config = {
  httpProtocol: '{{ config.httpProtocol }}',
  wsProtocol: '{{ config.wsProtocol }}',
  vm: {
    main: '{{ config.vm.main }}',
    frontend: '{{ config.vm.frontend }}',
    slm: '{{ config.vm.slm }}',
    // ...
  },
  port: {
    backend: {{ config.port.backend }},
    frontend: {{ config.port.frontendServed }},
    slmApi: {{ config.port.slmApi }},
    // ...
  }
}</pre>
      </div>
    </div>
  </div>
</template>
