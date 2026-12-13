// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Set/unset status of setup-wizard secrets (#23103).
 *
 * Reads metadata only (GET /secrets). The plaintext value is never fetched.
 */

import { computed, ref, type ComputedRef, type Ref } from 'vue'
import { createLogger } from '@autobot/ui'

const logger = createLogger('WizardSecretStatus')

type ListSecrets = () => Promise<{ key: string }[]>

interface WizardSecretStatus {
  secretIsSet: Ref<Record<string, boolean>>
  loadSecretStatus: () => Promise<void>
  refreshAfterSave: () => Promise<void>
  hfPlaceholderKey: ComputedRef<string>
  secretsStepLabelKey: ComputedRef<string>
}

export function useWizardSecretStatus(
  listSecrets: ListSecrets,
  keys: string[],
  values: Ref<Record<string, string>>,
): WizardSecretStatus {
  const secretIsSet = ref<Record<string, boolean>>(
    Object.fromEntries(keys.map((k): [string, boolean] => [k, false])),
  )

  async function loadSecretStatus(): Promise<void> {
    try {
      const present = new Set((await listSecrets()).map(s => s.key))
      for (const key of keys) secretIsSet.value[key] = present.has(key)
    } catch (err) {
      logger.error('Failed to read secret status:', err)
    }
  }

  // After a save: saveSecrets upserts only non-blank values, so mark those keys set
  // (survives a failed reload), drop the typed plaintext, then re-read status.
  async function refreshAfterSave(): Promise<void> {
    for (const key of keys) {
      if (values.value[key]?.trim()) secretIsSet.value[key] = true
      values.value[key] = ''
    }
    await loadSecretStatus()
  }

  const hfPlaceholderKey = computed(() =>
    secretIsSet.value.hf_token ? 'setupWizardView.keyAlreadySetPlaceholder' : 'setupWizardView.hf',
  )
  // "Continue" when a value is already stored or the user typed one; otherwise "Skip".
  const secretsStepLabelKey = computed(() => {
    const proceed = Object.values(secretIsSet.value).some(Boolean) || Object.values(values.value).some(Boolean)
    return proceed ? 'setupWizardView.continue' : 'setupWizardView.skipStep'
  })

  return { secretIsSet, loadSecretStatus, refreshAfterSave, hfPlaceholderKey, secretsStepLabelKey }
}
