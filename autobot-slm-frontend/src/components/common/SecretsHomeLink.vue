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

const configured = ref(false)

async function refresh(): Promise<void> {
  configured.value = false
  if (!props.secretKey) return
  try {
    const secrets = await useSecretsApi().listSecrets()
    configured.value = secrets.some((s) => s.key === props.secretKey)
  } catch {
    // Non-fatal: reads "not configured"; the link to the secrets page still works.
    configured.value = false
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
        <BaseBadge :variant="configured ? 'success' : 'warning'" size="sm" tone="subtle">
          {{ configured ? $t('secretsHomeLink.configured') : $t('secretsHomeLink.notConfigured') }}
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
