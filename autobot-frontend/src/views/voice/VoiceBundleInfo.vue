<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!--
  VoiceBundleInfo.vue — read-only panel showing the user's active voice toolset bundle.
  GH#7422 — per-user voice toolset bundle + settings UI.
-->
<template>
  <div class="voice-bundle-info">
    <div v-if="loading" class="vbi-loading">
      <Icon name="sync-alt" :spin="true" />
      <span>{{ t('voiceBundle.loading') }}</span>
    </div>

    <div v-else-if="error" class="vbi-error">
      <Icon name="exclamation-circle" />
      <span>{{ error }}</span>
    </div>

    <div v-else-if="bundleInfo" class="vbi-content">
      <div class="vbi-label">{{ t('voiceBundle.activeToolset') }}</div>
      <div class="vbi-value">
        <span class="vbi-bundle-name">{{ bundleLabel(bundleInfo.bundle_name) }}</span>
        <span class="vbi-tool-count">{{ t('voiceBundle.toolCount', { count: bundleInfo.tool_count }) }}</span>
      </div>
      <div class="vbi-resolution">
        {{ t('voiceBundle.source') }}
        <span class="vbi-resolution-tag" :class="`vbi-res--${bundleInfo.resolution}`">
          {{ t(`voiceBundle.resolution.${bundleInfo.resolution}`) }}
        </span>
      </div>
    </div>

    <div v-else class="vbi-empty">
      <Icon name="microphone" />
      <span>{{ t('voiceBundle.none') }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { inject, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import Icon from '@/components/ui/Icon.vue'
import {
  useVoiceBundle,
  useVoiceBundleLabel,
  VOICE_BUNDLE_STATE_KEY,
} from '@/composables/useVoiceBundle'
import type { VoiceBundleInjectedState } from '@/composables/useVoiceBundle'

const { t } = useI18n()
const bundleLabel = useVoiceBundleLabel()

const injected = inject<VoiceBundleInjectedState | null>(VOICE_BUNDLE_STATE_KEY, null)
const composable = injected === null ? useVoiceBundle() : null
const bundleInfo = injected?.bundleInfo ?? composable!.bundleInfo
const loading = injected?.loading ?? composable!.loading
const error = injected?.error ?? composable!.error

onMounted(() => {
  if (composable) composable.fetchMyBundle()
})
</script>

<style scoped>
.voice-bundle-info {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
}

.vbi-loading,
.vbi-error,
.vbi-empty {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.vbi-error {
  color: var(--alert-text);
}

.vbi-content {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-0-5);
}

.vbi-label {
  font-size: var(--text-xs);
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--text-secondary);
}

.vbi-value {
  display: flex;
  align-items: baseline;
  gap: var(--spacing-1-5);
}

.vbi-bundle-name {
  font-size: var(--text-base);
  font-weight: 600;
  color: var(--text-primary);
}

.vbi-tool-count {
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.vbi-resolution {
  font-size: var(--text-xs);
  color: var(--text-secondary);
  display: flex;
  align-items: center;
  gap: var(--spacing-1);
}

.vbi-resolution-tag {
  display: inline-block;
  padding: 1px var(--spacing-1-5);
  border-radius: var(--radius-full);
  font-size: 0.7rem;
  font-weight: 600;
}

.vbi-res--user_override {
  background: var(--color-warning-bg);
  color: var(--warn-fg);
}

.vbi-res--role_default {
  background: var(--color-info-bg);
  color: var(--info-fg);
}

.vbi-res--global_env {
  background: var(--surface2);
  color: var(--text-secondary);
}
</style>
