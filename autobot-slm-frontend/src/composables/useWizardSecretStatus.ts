// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Set/unset status of setup-wizard secrets (#23103).
 *
 * Reads metadata only (GET /secrets). The plaintext value is never fetched.
 */

import { ref, type Ref } from 'vue'
import { createLogger } from '@autobot/ui'

const logger = createLogger('WizardSecretStatus')

type ListSecrets = () => Promise<{ key: string }[]>

export function useWizardSecretStatus(
  listSecrets: ListSecrets,
  keys: string[],
): { secretIsSet: Ref<Record<string, boolean>>; loadSecretStatus: () => Promise<void> } {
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

  return { secretIsSet, loadSecretStatus }
}
