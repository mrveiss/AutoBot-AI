// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Whether a provider key is stored, from the two places the main backend keeps one: its System vault, asked
 * through the SLM backend's service identity, and its file store (GET /api/secrets/: names, never values).
 * "Not stored" is answered only when both were read (#17813).
 */
import { computed, ref } from 'vue'
import { createLogger } from '@autobot/ui'
import { autobotApiErrorMessage, createAutobotBackendClient } from '@/composables/useAutobotApi'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { useSecretsApi, type ProviderKeyStatusResponse } from '@/composables/useSecretsApi'

interface SecretNames {
  secrets?: { name?: string }[]
}

const logger = createLogger('ProviderKeyStatus')

export function useProviderKeyStatus() {
  const client = createAutobotBackendClient()
  const api = useSecretsApi()
  const fileStore = useLatestLoad()
  const vault = useLatestLoad()
  // null: that store has not been read, so it says nothing about a name
  const inFiles = ref<Set<string> | null>(null)
  const inVault = ref<Set<string> | null>(null)
  const vaultUnreadable = ref(false)

  const readFiles = (failureText: string) =>
    fileStore.load<SecretNames>(
      async () => {
        const body: SecretNames = await client.get('/secrets/')
        // an answer without a list (a proxy's page, for one) is not an empty store
        if (!Array.isArray(body.secrets)) throw new Error('the answer holds no list of secrets')
        return body
      },
      (body) => {
        inFiles.value = new Set(body.secrets?.map((secret) => secret.name ?? ''))
      },
      (err) => {
        inFiles.value = null
        logger.error('Failed to read the stored secret names', err)
        return autobotApiErrorMessage(err, failureText)
      },
    )

  function applyVault(body: ProviderKeyStatusResponse): void {
    vaultUnreadable.value = !body.vault_readable
    const held = body.keys.filter((key) => key.stored).map((key) => key.name)
    inVault.value = body.vault_readable ? new Set(held) : null
  }

  const readVault = (failureText: string) =>
    vault.load(api.getProviderKeyStatus, applyVault, (err) => {
      inVault.value = null
      vaultUnreadable.value = false // the request failed: the error alert says so
      logger.error('Failed to read the provider key status', err)
      return autobotApiErrorMessage(err, failureText)
    })

  /** True when either store holds *name*, false when both say no, null while that cannot be told. */
  function stored(name: string): boolean | null {
    if (inFiles.value?.has(name) || inVault.value?.has(name)) return true
    return inFiles.value && inVault.value ? false : null
  }

  return {
    loading: computed(() => fileStore.loading.value || vault.loading.value),
    error: computed(() => vault.error.value || fileStore.error.value),
    vaultUnreadable,
    stored,
    refresh: (failureText: string) => Promise.all([readFiles(failureText), readVault(failureText)]),
  }
}
