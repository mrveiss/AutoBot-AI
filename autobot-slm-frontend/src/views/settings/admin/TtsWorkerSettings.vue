// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseAlert } from '@autobot/ui'
/**
 * TtsWorkerSettings - TTS worker configuration (#23316)
 *
 * Admin-only page. The AudioSeal watermark switch is stored on the SLM and
 * pushed to the nodes that run the TTS worker via Ansible.
 */

import { ref, reactive, onMounted, onBeforeUnmount } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTtsWorkerConfigApi, type TtsWorkerConfig } from '@/composables/useTtsWorkerConfigApi'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'

const { t } = useI18n()
const api = useTtsWorkerConfigApi()

const loading = ref(false)
const saving = ref(false)
const applying = ref(false)
const error = ref<string | null>(null)
const success = ref<string | null>(null)
const hasUnsavedChanges = ref(false)
// A failed load leaves the defaults on screen; saving them would overwrite a stored "on" with "off".
const loadFailed = ref(false)
let successTimer: ReturnType<typeof setTimeout> | null = null

const config = reactive<TtsWorkerConfig>({ watermark_enabled: false })

function markDirty() {
  hasUnsavedChanges.value = true
}

function showSuccessMsg(msg: string) {
  success.value = msg
  if (successTimer) clearTimeout(successTimer)
  successTimer = setTimeout(() => { success.value = null }, 3000)
}

async function fetchConfig(): Promise<void> {
  loading.value = true
  error.value = null
  try {
    const resp = await api.getConfig()
    Object.assign(config, resp.config)
    hasUnsavedChanges.value = false
    loadFailed.value = false
  } catch (e: unknown) {
    loadFailed.value = true
    error.value = autobotApiErrorMessage(e, t('settings.admin.ttsWorkerSettings.failedToLoad'))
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
    showSuccessMsg(t('settings.admin.ttsWorkerSettings.saved'))
  } catch (e: unknown) {
    error.value = autobotApiErrorMessage(e, t('settings.admin.ttsWorkerSettings.failedToSave'))
  } finally {
    saving.value = false
  }
}

// #24399: the role marks each node whose venv torch is not the pinned one, where it installed nothing.
function torchNotPinnedNodes(output: string | null | undefined): string {
  const marks = (output ?? '').matchAll(/TTS_TORCH_NOT_PINNED\[([^\]]+)\]/g)
  return [...new Set([...marks].map((mark) => mark[1]))].join(', ')
}

/** The nodes the run's recap counts as unreachable or failed, without those refused for their torch. */
function otherFailedNodes(output: string, refused: string): string {
  const recap = output.slice(Math.max(output.lastIndexOf('PLAY RECAP'), 0))
  const failed = recap.matchAll(/^\s*(\S+)\s*:\s*ok=\d+.*?(?:unreachable|failed)=[1-9]/gm)
  return [...failed].map((line) => line[1]).filter((node) => !refused.split(', ').includes(node)).join(', ')
}

function applyFailureText({ output, message }: Awaited<ReturnType<typeof api.applyToNodes>>): string {
  const nodes = torchNotPinnedNodes(output)
  if (!nodes) return message || t('settings.admin.ttsWorkerSettings.applyFailed')
  const refused = t('settings.admin.ttsWorkerSettings.torchNotPinned', { nodes })
  const others = otherFailedNodes(output ?? '', nodes)
  return others ? `${refused} ${t('settings.admin.ttsWorkerSettings.otherNodesFailed', { nodes: others })}` : refused
}

async function applyToNodes(): Promise<void> {
  if (hasUnsavedChanges.value) {
    error.value = t('settings.admin.ttsWorkerSettings.saveBeforeApply')
    return
  }
  applying.value = true
  error.value = null
  try {
    const resp = await api.applyToNodes()
    if (resp.success) {
      showSuccessMsg(t('settings.admin.ttsWorkerSettings.applied', { count: resp.node_count }))
    } else {
      error.value = t('settings.admin.ttsWorkerSettings.savedNotApplied', { reason: applyFailureText(resp) })
    }
  } catch (e: unknown) {
    error.value = autobotApiErrorMessage(e, t('settings.admin.ttsWorkerSettings.failedToApply'))
  } finally {
    applying.value = false
  }
}

onMounted(fetchConfig)
onBeforeUnmount(() => { if (successTimer) clearTimeout(successTimer) })
</script>

<template>
  <div class="p-6 space-y-6">
    <BaseAlert v-if="error" variant="error" :message="error" dismissible :dismiss-label="$t('settings.admin.ttsWorkerSettings.dismissError')" @dismiss="error = null" />

    <BaseAlert v-if="success" variant="success" :message="success" />

    <div class="flex items-center justify-between">
      <div>
        <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.admin.ttsWorkerSettings.title') }}</h2>
        <p class="text-sm text-autobot-text-tertiary mt-1">{{ $t('settings.admin.ttsWorkerSettings.description') }}</p>
      </div>
      <div class="flex items-center gap-3">
        <button
          v-if="loadFailed"
          data-test="retry"
          :disabled="loading"
          class="px-4 py-2 bg-autobot-bg-tertiary text-autobot-text-secondary rounded-lg hover:bg-autobot-bg-active disabled:opacity-50 transition-colors text-sm font-medium"
          @click="fetchConfig"
        >
          {{ $t('settings.admin.ttsWorkerSettings.retry') }}
        </button>
        <span v-if="hasUnsavedChanges" class="text-sm text-autobot-warning font-medium">{{ $t('settings.admin.ttsWorkerSettings.unsavedChanges') }}</span>
        <button
          data-test="save"
          :disabled="loadFailed || !hasUnsavedChanges || saving"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed transition-colors text-sm font-medium"
          @click="saveConfig"
        >
          {{ saving ? $t('settings.admin.ttsWorkerSettings.saving') : $t('settings.admin.ttsWorkerSettings.save') }}
        </button>
        <button
          data-test="apply"
          :disabled="loadFailed || hasUnsavedChanges || applying"
          class="px-4 py-2 bg-autobot-primary text-autobot-text-on-primary rounded-lg hover:bg-autobot-primary-hover disabled:opacity-50 disabled:cursor-not-allowed transition-colors text-sm font-medium"
          @click="applyToNodes"
        >
          {{ applying ? $t('settings.admin.ttsWorkerSettings.applying') : $t('settings.admin.ttsWorkerSettings.apply') }}
        </button>
      </div>
    </div>

    <div class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6">
      <label class="flex items-start gap-3">
        <input
          v-model="config.watermark_enabled"
          data-test="watermark"
          type="checkbox"
          :disabled="loading || loadFailed || saving"
          class="mt-1 h-4 w-4 rounded border-autobot-border-strong"
          @change="markDirty"
        />
        <span>
          <span class="block text-sm font-semibold text-autobot-text-primary">{{ $t('settings.admin.ttsWorkerSettings.watermarkLabel') }}</span>
          <span class="block text-xs text-autobot-text-tertiary mt-1">{{ $t('settings.admin.ttsWorkerSettings.watermarkHint') }}</span>
        </span>
      </label>
    </div>
  </div>
</template>
