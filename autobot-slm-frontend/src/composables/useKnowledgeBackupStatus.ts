// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The state of the daily knowledge backup (#22665). The MAIN backend runs it (backup/scheduler.py), so
 * it is read through the shared main-backend client; the route takes administrators only.
 */
import { ref } from 'vue'
import { createLogger } from '@autobot/ui'
import { createAutobotBackendClient } from '@/composables/useAutobotApi'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { errorText } from '@/utils/errorText'

const logger = createLogger('KnowledgeBackupStatus')

export interface KnowledgeBackupStatus {
  /** `running` or `stopped`; `unavailable` when the backend has not started it (yet), and then nothing below is sent. */
  status: string
  /** The last run that the backend knows of, and how it ended. */
  last_backup_at?: string | null
  last_backup_result?: { status?: string } | null
  next_run_at?: string
}

export function useKnowledgeBackupStatus() {
  const client = createAutobotBackendClient()
  const { loading, error, load: loadLatest } = useLatestLoad()
  const backup = ref<KnowledgeBackupStatus | null>(null)

  function load(): Promise<void> {
    return loadLatest(
      () => client.get<KnowledgeBackupStatus>('/system/backup/status'),
      (found) => { backup.value = found },
      (err) => {
        logger.warn('The knowledge backup status could not be read:', err)
        backup.value = null
        return errorText(err)
      },
    )
  }

  return { backup, loading, error, load }
}
