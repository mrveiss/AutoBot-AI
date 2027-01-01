// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert, createLogger, BaseSpinner, Icon, EmptyState } from '@autobot/ui'

const logger = createLogger('BrowserTool')
/**
 * BrowserTool - Browser Automation Interface
 *
 * Control the Playwright-based browser automation system.
 * Migrated from main AutoBot frontend - Issue #729.
 */

import { ref, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { autobotApiErrorMessage, useAutobotApi } from '@/composables/useAutobotApi'
import { parseBrowseUrl } from '@/utils/browseUrl'
import {
  readBrowserVmStatus,
  readFleetMembershipSource,
  type BrowserUiStatus,
} from '@/utils/browserVmStatus'

const api = useAutobotApi()
const { t } = useI18n()

// State
const loading = ref(false)
const error = ref<string | null>(null)
// Empty by default: the backend admits only an absolute http(s) URL, so there is no
// default that could be submitted as-is (#22142).
const url = ref('')
const screenshot = ref<string | null>(null)
/** The address the Go button would submit; null while the field is empty or not an http(s) URL. */
const addressTarget = computed<string | null>(() => parseBrowseUrl(url.value))
const urlHint = computed<string | null>(() =>
  url.value.trim() !== '' && addressTarget.value === null ? t('tools.admin.browserTool.invalidUrl') : null,
)
const browserStatus = ref<BrowserUiStatus>('unknown')

const isConnected = ref(false)
/** Set when the backend answered from configured hosts, not the live registry. */
const fleetDegraded = ref(false)

async function checkStatus(): Promise<void> {
  try {
    const data = await api.getBrowserStatus()
    // #15228: this read `data.status` and compared it to 'connected'/'ready'.
    // The route nests the field under `browser_vm` AND uses a different
    // vocabulary, so the indicator could never read connected. One helper owns
    // both halves of that contract now.
    browserStatus.value = readBrowserVmStatus(data)
    isConnected.value = browserStatus.value === 'connected'
    fleetDegraded.value = readFleetMembershipSource(data) === 'ssot_fallback'
  } catch (e) {
    logger.error('Failed to check browser status:', e)
    browserStatus.value = 'unknown'
    isConnected.value = false
  }
}

// Bumped by every navigation action; a reply that is no longer the latest is dropped so it cannot
// replace the address, picture or loading state of a newer navigation (#22142). On a same-type double
// click the later reply wins, and the server still executes both.
let navSeq = 0

async function startBrowser(): Promise<void> {
  const target = parseBrowseUrl(url.value)
  if (target === null) {
    error.value = t('tools.admin.browserTool.invalidUrl')
    return
  }
  const seq = ++navSeq
  loading.value = true
  error.value = null
  browserStatus.value = 'connecting'

  try {
    await api.browserNavigate(target)
    if (seq !== navSeq) return
    isConnected.value = true
    browserStatus.value = 'connected'
    await takeScreenshot(seq)
  } catch (e: unknown) {
    if (seq !== navSeq) return
    // Surface the backend detail (e.g. "URL not in whitelist") when available (#985)
    error.value = autobotApiErrorMessage(e, t('tools.admin.browserTool.startFailed'))
    browserStatus.value = 'disconnected'
  } finally {
    if (seq === navSeq) loading.value = false
  }
}

function closeBrowser(): void {
  // Invalidate any pending navigation or history reply so it cannot restore the address or picture after Close.
  navSeq++
  loading.value = false
  isConnected.value = false
  screenshot.value = null
  browserStatus.value = 'disconnected'
}

async function navigate(): Promise<void> {
  if (!isConnected.value) return
  const target = parseBrowseUrl(url.value)
  if (target === null) {
    error.value = t('tools.admin.browserTool.invalidUrl')
    return
  }

  const seq = ++navSeq
  loading.value = true
  error.value = null

  try {
    await api.browserNavigate(target)
    if (seq !== navSeq) return
    await takeScreenshot(seq)
  } catch (e: unknown) {
    if (seq !== navSeq) return
    error.value = autobotApiErrorMessage(e, t('tools.admin.browserTool.navigateFailed'))
  } finally {
    if (seq === navSeq) loading.value = false
  }
}

async function takeScreenshot(seq: number): Promise<void> {
  if (!isConnected.value) return

  try {
    const data = await api.browserScreenshot()
    if (seq !== navSeq) return
    screenshot.value = (data.base64_image as string) || null
  } catch (e) {
    logger.error('Failed to take screenshot:', e)
  }
}

function refreshScreenshot(): Promise<void> {
  return takeScreenshot(navSeq)
}

/**
 * Apply a Back/Forward/Refresh reply: the worker returns the page it landed on (`url`) and its
 * picture (`screenshot`), so the address bar follows history instead of keeping the typed text (#22142).
 */
async function applyHistoryResult(data: Record<string, unknown>, seq: number): Promise<void> {
  if (seq !== navSeq) return
  const landed = typeof data.url === 'string' ? parseBrowseUrl(data.url) : null
  if (landed !== null) url.value = data.url as string
  if (typeof data.screenshot === 'string' && data.screenshot !== '') {
    screenshot.value = data.screenshot
    return
  }
  await takeScreenshot(seq)
}

async function goBack(): Promise<void> {
  if (!isConnected.value) return
  const seq = ++navSeq
  try {
    const data = await api.browserGoBack()
    if (seq !== navSeq) return
    await applyHistoryResult(data, seq)
  } catch (e) {
    if (seq !== navSeq) return
    error.value = autobotApiErrorMessage(e, t('tools.admin.browserTool.backFailed'))
  } finally {
    // Only guards non-UI callers: the history buttons are disabled while loading.
    if (seq === navSeq) loading.value = false
  }
}

async function goForward(): Promise<void> {
  if (!isConnected.value) return
  const seq = ++navSeq
  try {
    const data = await api.browserGoForward()
    if (seq !== navSeq) return
    await applyHistoryResult(data, seq)
  } catch (e) {
    if (seq !== navSeq) return
    error.value = autobotApiErrorMessage(e, t('tools.admin.browserTool.forwardFailed'))
  } finally {
    // Only guards non-UI callers: the history buttons are disabled while loading.
    if (seq === navSeq) loading.value = false
  }
}

async function refresh(): Promise<void> {
  if (!isConnected.value) return
  const seq = ++navSeq
  try {
    const data = await api.browserRefresh()
    if (seq !== navSeq) return
    await applyHistoryResult(data, seq)
  } catch (e) {
    if (seq !== navSeq) return
    error.value = autobotApiErrorMessage(e, t('tools.admin.browserTool.refreshFailed'))
  } finally {
    // Only guards non-UI callers: the history buttons are disabled while loading.
    if (seq === navSeq) loading.value = false
  }
}

function handleKeydown(event: KeyboardEvent): void {
  if (event.key === 'Enter') {
    navigate()
  }
}

onMounted(() => {
  checkStatus()
})
</script>

<template>
  <div class="p-6 h-full flex flex-col">
    <!-- Browser Container -->
    <div class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-autobot-border flex-1 flex flex-col overflow-hidden">
      <!-- Browser Chrome -->
      <div class="bg-autobot-bg-tertiary border-b border-autobot-border px-4 py-2">
        <!-- Status Bar -->
        <div class="flex items-center gap-4 mb-2">
          <div class="flex items-center gap-2">
            <div
              class="w-2 h-2 rounded-full"
              :class="{
                'bg-autobot-dot-ok': browserStatus === 'connected',
                'bg-autobot-dot-warn animate-pulse': browserStatus === 'connecting',
                'bg-autobot-dot-warn': browserStatus === 'degraded',
                'bg-autobot-dot-idle': browserStatus === 'unknown',
                'bg-autobot-dot-bad': browserStatus === 'disconnected'
              }"
            ></div>
            <span class="text-xs text-autobot-text-secondary">{{ $t(`tools.admin.browserTool.status.${browserStatus}`) }}</span>
            <span v-if="fleetDegraded" class="bg-autobot-pill-warn-bg px-2 rounded-sm w-fit text-xs text-autobot-pill-warn-fg">
              {{ $t('tools.admin.browserTool.fleetDegraded') }}
            </span>
          </div>

          <button
            v-if="!isConnected"
            @click="startBrowser"
            :disabled="loading || addressTarget === null"
            class="px-3 py-1 text-xs bg-autobot-success text-(--text-on-success) rounded-sm hover:bg-autobot-success-hover transition-colors disabled:opacity-50"
          >
            {{ $t('tools.admin.browserTool.startBrowser') }}
          </button>
          <button
            v-else
            @click="closeBrowser"
            :disabled="loading"
            class="px-3 py-1 text-xs bg-autobot-error-solid text-(--text-on-error) rounded-sm hover:bg-(--color-error-solid-hover) transition-colors disabled:opacity-50"
          >
            {{ $t('tools.admin.browserTool.closeBrowser') }}
          </button>
        </div>

        <!-- Navigation Bar -->
        <div class="flex items-center gap-2">
          <!-- Navigation Buttons -->
          <div class="flex items-center gap-1">
            <button
              @click="goBack"
              :disabled="!isConnected || loading"
              class="p-2 text-autobot-text-secondary hover:bg-autobot-bg-active rounded-lg transition-colors disabled:opacity-50 flex"
              :title="$t('tools.admin.browserTool.back')"
            >
              <Icon name="chevron-left" size="sm" />
            </button>
            <button
              @click="goForward"
              :disabled="!isConnected || loading"
              class="p-2 text-autobot-text-secondary hover:bg-autobot-bg-active rounded-lg transition-colors disabled:opacity-50 flex"
              :title="$t('tools.admin.browserTool.forward')"
            >
              <Icon name="chevron-right" size="sm" />
            </button>
            <button
              @click="refresh"
              :disabled="!isConnected || loading"
              class="p-2 text-autobot-text-secondary hover:bg-autobot-bg-active rounded-lg transition-colors disabled:opacity-50 flex"
              :title="$t('tools.admin.browserTool.refresh')"
            >
              <Icon name="refresh" size="sm" :spin="loading" />
            </button>
          </div>

          <!-- URL Bar -->
          <div class="flex-1 flex items-center gap-2">
            <div class="relative flex-1">
              <Icon name="globe" size="sm" class="absolute left-3 top-1/2 -translate-y-1/2 text-autobot-text-tertiary" />
              <input
                v-model="url"
                @keydown="handleKeydown"
                type="text"
                class="w-full pl-10 pr-4 py-2 border border-autobot-border-strong rounded-full focus:ring-2 focus:ring-autobot-primary focus:border-autobot-primary text-sm"
                :placeholder="$t('tools.admin.browserTool.enterURL')"
              />
            </div>
            <button
              @click="navigate"
              :disabled="!isConnected || loading || addressTarget === null"
              :title="urlHint ?? undefined"
              class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors disabled:opacity-50 text-sm"
            >
              {{ $t('tools.admin.browserTool.go') }}
            </button>
          </div>

          <!-- Screenshot -->
          <button
            @click="refreshScreenshot"
            :disabled="!isConnected || loading"
            class="p-2 text-autobot-text-secondary hover:bg-autobot-bg-active rounded-lg transition-colors disabled:opacity-50 flex"
            :title="$t('tools.admin.browserTool.takeScreenshot')"
          >
            <Icon name="camera" size="sm" />
          </button>
        </div>
        <p v-if="urlHint" class="mt-1 text-xs text-autobot-text-tertiary" role="status">{{ urlHint }}</p>
      </div>

      <!-- Error Message -->
      <BaseAlert v-if="error" variant="error" class="m-4" :message="error" />

      <!-- Browser Viewport -->
      <div class="flex-1 bg-autobot-bg-tertiary overflow-auto flex items-center justify-center">
        <div v-if="loading && !screenshot" class="text-center">
          <BaseSpinner size="lg" class="text-autobot-primary" />
          <p class="mt-4 text-autobot-text-tertiary">{{ $t('tools.admin.browserTool.loading') }}</p>
        </div>

        <EmptyState v-else-if="!isConnected" :heading-level="3">
          <template #icon><Icon name="globe" size="3xl" /></template>
          <template #title>
            {{ $t('tools.admin.browserTool.browserAutomation') }}
          </template>
          <template #description>
            {{ $t('tools.admin.browserTool.clickStartBrowserTo') }}
          </template>
        </EmptyState>

        <img
          v-else-if="screenshot"
          :src="`data:image/png;base64,${screenshot}`"
          :alt="$t('tools.admin.browserTool.browserScreenshot')"
          class="max-w-full max-h-full object-contain"
        />

        <div v-else class="text-center p-8">
          <p class="text-autobot-text-tertiary">{{ $t('tools.admin.browserTool.noScreenshotAvailable') }}</p>
          <button
            @click="refreshScreenshot"
            class="mt-4 px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover transition-colors text-sm"
          >
            {{ $t('tools.admin.browserTool.takeScreenshot') }}
          </button>
        </div>
      </div>
    </div>

  </div>
</template>
