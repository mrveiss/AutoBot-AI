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
  /** True when the latest status read failed: set/unset is then unknown, not "unset". */
  statusLoadFailed: Ref<boolean>
  loadSecretStatus: () => Promise<void>
  /** Capture the values about to be submitted; refreshAfterSave clears only fields still equal to it. */
  snapshotValues: () => Record<string, string>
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
  const statusLoadFailed = ref(false)
  let generation = 0
  let submitted: Record<string, string> | null = null

  // Only the newest request may apply its result; older, late responses are dropped.
  async function loadSecretStatus(): Promise<void> {
    const mine = ++generation
    try {
      const present = new Set((await listSecrets()).map(s => s.key))
      if (mine !== generation) return
      for (const key of keys) secretIsSet.value[key] = present.has(key)
      statusLoadFailed.value = false
    } catch (err) {
      logger.error('Failed to read secret status:', err)
      if (mine === generation) statusLoadFailed.value = true // confirmed status is preserved
    }
  }

  function snapshotValues(): Record<string, string> {
    submitted = { ...values.value }
    return submitted
  }

  // After a save: saveSecrets upserts only non-blank values, so mark those keys set
  // (survives a failed reload), drop the submitted plaintext unless the user has since
  // edited the field, then re-read status.
  async function refreshAfterSave(): Promise<void> {
    const sent = submitted ?? { ...values.value }
    submitted = null
    for (const key of keys) {
      if (sent[key]?.trim()) secretIsSet.value[key] = true
      if (values.value[key] === sent[key]) values.value[key] = ''
    }
    await loadSecretStatus()
  }

  const hfPlaceholderKey = computed(() =>
    secretIsSet.value.hf_token ? 'setupWizardView.keyAlreadySetPlaceholder' : 'setupWizardView.hf',
  )
  // "Continue" when a value is stored, typed, or status is unknown (failed read); otherwise "Skip".
  const secretsStepLabelKey = computed(() => {
    const proceed = statusLoadFailed.value || Object.values(secretIsSet.value).some(Boolean) ||
      Object.values(values.value).some(Boolean)
    return proceed ? 'setupWizardView.continue' : 'setupWizardView.skipStep'
  })

  return {
    secretIsSet, statusLoadFailed, loadSecretStatus, snapshotValues, refreshAfterSave,
    hfPlaceholderKey, secretsStepLabelKey,
  }
}
