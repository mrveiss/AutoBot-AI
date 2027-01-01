<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  ProviderKeysSettings: which provider keys the installation's roles need and whether each is stored. It changes
  nothing: a key is set on the Secrets page. Moved from the main app's setup wizard (#22630, #17813).
-->
<script setup lang="ts">
import { onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseCard } from '@autobot/ui'
import { useProviderKeyStatus } from '@/composables/useProviderKeyStatus'
import { getUserAppScreenUrl } from '@/config/ssot-config'
import { PROVIDER_KEY_ROLES, type ProviderKey } from '@/constants/providerKeys'

const NS = 'settings.providerKeys'
const { t } = useI18n()
const { loading, error, vaultUnreadable, stored, refresh } = useProviderKeyStatus()
const secretsPage = getUserAppScreenUrl('secrets')

// Missing means in neither store: one that was not read proves no absence.
function status(key: ProviderKey): { label: string; variant: 'success' | 'error' | 'warning' | 'neutral' } {
  const held = stored(key.name)
  if (held) return { label: `${NS}.statusReady`, variant: 'success' }
  if (loading.value) return { label: `${NS}.statusLoading`, variant: 'neutral' }
  if (held === null) return { label: `${NS}.statusUnknown`, variant: 'warning' }
  if (key.required) return { label: `${NS}.statusMissing`, variant: 'error' }
  return { label: `${NS}.statusSkipped`, variant: 'neutral' }
}

const load = () => refresh(t(`${NS}.loadFailed`))

onMounted(load)
</script>

<template>
  <div class="p-6 space-y-4">
    <div>
      <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.providerKeys.title') }}</h2>
      <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.providerKeys.description') }}</p>
    </div>

    <BaseAlert v-if="error" variant="error" :message="error" data-testid="provider-keys-failed">
      <template #actions>
        <BaseButton size="sm" variant="secondary" data-testid="provider-keys-retry" @click="load">
          {{ $t('common.polling.retry') }}
        </BaseButton>
      </template>
    </BaseAlert>
    <BaseAlert
      v-else-if="vaultUnreadable && !loading"
      variant="warning"
      :message="$t('settings.providerKeys.vaultUnread')"
      data-testid="provider-keys-vault-unread"
    >
      <template #actions>
        <BaseButton size="sm" variant="secondary" data-testid="provider-keys-vault-retry" @click="load">
          {{ $t('common.polling.retry') }}
        </BaseButton>
      </template>
    </BaseAlert>

    <BaseCard v-for="role in PROVIDER_KEY_ROLES" :key="role.id">
      <div class="space-y-3">
        <h3 class="text-sm font-semibold text-autobot-text-primary">{{ $t(role.nameKey) }}</h3>
        <div
          v-for="key in role.keys"
          :key="key.name"
          class="space-y-1 text-sm"
          :data-testid="`provider-key-${key.name}`"
        >
          <div class="flex flex-wrap items-center gap-2">
            <code class="font-semibold text-autobot-text-primary">{{ key.name }}</code>
            <span class="text-autobot-text-tertiary">
              {{ $t(key.required ? 'settings.providerKeys.required' : 'settings.providerKeys.optional') }}
            </span>
            <BaseBadge :variant="status(key).variant" size="sm">{{ $t(status(key).label) }}</BaseBadge>
          </div>
          <p class="text-autobot-text-tertiary">{{ $t(key.descriptionKey) }}</p>
          <div class="flex flex-wrap gap-4">
            <a
              :href="key.sourceUrl"
              target="_blank"
              rel="noopener noreferrer"
              class="text-autobot-primary hover:underline"
            >
              {{ $t('settings.providerKeys.acceptLicense') }}
            </a>
            <a :href="secretsPage" target="_blank" rel="noopener" class="text-autobot-primary hover:underline">
              {{ $t('settings.providerKeys.setKeyLink') }}
            </a>
          </div>
        </div>
      </div>
    </BaseCard>
  </div>
</template>
