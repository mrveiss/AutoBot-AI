// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
/**
 * SecretsHomeLink (#22630) - the SLM secrets page is the one home for
 * credentials, so a form that needs one shows its configured status and a
 * link to that key there instead of a second input. `secretKey` is null while
 * the owning record does not exist yet (the key is only known after save).
 */
import { ref, watch } from 'vue'
import { BaseBadge, BaseFormField } from '@autobot/ui'
import { useSecretsApi } from '@/composables/useSecretsApi'

const props = defineProps<{ label: string; secretKey: string | null }>()

type LinkState = 'configured' | 'missing' | 'unknown' | 'loading'
const STATES: Record<LinkState, { variant: 'success' | 'warning' | 'neutral'; label: string }> = {
  configured: { variant: 'success', label: 'secretsHomeLink.configured' },
  missing: { variant: 'warning', label: 'secretsHomeLink.notConfigured' },
  // Until the read settles nothing is known: neither configured nor missing.
  loading: { variant: 'neutral', label: 'secretsHomeLink.checking' },
  // A failed read is not a missing secret.
  unknown: { variant: 'neutral', label: 'secretsHomeLink.statusUnavailable' },
}
const state = ref<LinkState>('loading')
let latest = 0 // only the newest read may set the state

async function refresh(): Promise<void> {
  const token = ++latest
  state.value = 'loading'
  if (!props.secretKey) return
  try {
    const secrets = await useSecretsApi().listSecrets()
    if (token !== latest) return
    // "missing" only once a successful response confirms the key is absent.
    state.value = secrets.some((s) => s.key === props.secretKey) ? 'configured' : 'missing'
  } catch {
    if (token !== latest) return
    // The list read failed: say so; the link to the secrets page still works.
    state.value = 'unknown'
  }
}

watch(() => props.secretKey, refresh, { immediate: true })
</script>

<template>
  <div data-testid="secrets-home-link">
    <BaseFormField :label="label">
      <p v-if="!secretKey" class="text-sm text-autobot-text-tertiary">
        {{ $t('secretsHomeLink.setAfterSave') }}
      </p>
      <p v-else class="text-sm text-autobot-text-secondary">
        <BaseBadge :variant="STATES[state].variant" size="sm" tone="subtle">
          {{ $t(STATES[state].label) }}
        </BaseBadge>
        <router-link
          :to="{ name: 'settings-admin-secrets', query: { key: secretKey } }"
          class="text-autobot-primary hover:underline"
        >
          {{ $t('secretsHomeLink.manage') }}
        </router-link>
      </p>
    </BaseFormField>
  </div>
</template>
