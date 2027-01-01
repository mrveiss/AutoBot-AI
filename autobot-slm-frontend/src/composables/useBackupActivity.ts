// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The backups and restores the Backups page shows, read again for as long as one of them has not ended
 * (#24267, #24387). One poller serves both; it stops with the component.
 */
import { computed, ref, shallowRef, watch } from 'vue'
import { createLogger, httpErrorText } from '@autobot/ui'
import { useBackupRecordsApi, type RestoreRecord } from '@/composables/useBackupRecordsApi'
import { throwUnlessLoaded, useDashboardPoller } from '@/composables/useDashboardPoller'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { useSlmApi } from '@/composables/useSlmApi'
import { BACKUP_POLL_MS } from '@/constants/api-timeouts'
import i18n from '@/i18n'
import type { Backup } from '@/types/slm'

const logger = createLogger('BackupActivity')

/** One list, its load status and a `load` that says whether the read worked. */
function useList<T>(read: () => Promise<T[]>, what: string) {
  const { loading, error, load: latest } = useLatestLoad()
  const rows = shallowRef<T[]>([])
  const wasRead = ref(false)

  async function load(): Promise<boolean> {
    let ok = true
    await latest(
      read,
      (found) => {
        rows.value = found
        wasRead.value = true
      },
      (err) => {
        ok = false
        logger.warn(`The ${what} could not be read:`, err)
        return httpErrorText(err, i18n.global.t('common.errors.unknown'))
      },
    )
    return ok
  }

  return { rows, loading, error, wasRead, load }
}

export function useBackupActivity() {
  const { getBackups } = useSlmApi()
  const { getRestores } = useBackupRecordsApi()
  const backups = useList<Backup>(() => getBackups(), 'backups')
  const restores = useList<RestoreRecord>(() => getRestores(), 'restores')

  /** Read both again; false when either could not be read. */
  async function reload(): Promise<boolean> {
    const read = await Promise.all([backups.load(), restores.load()])
    return read.every(Boolean)
  }

  const unfinished = computed(
    () =>
      backups.rows.value.some((b) => b.status === 'pending' || b.status === 'in_progress') ||
      restores.rows.value.some((r) => r.state === 'running'),
  )
  const poller = useDashboardPoller(async () => throwUnlessLoaded(await reload()), BACKUP_POLL_MS)
  watch(unfinished, (follow) => (follow ? poller.start('') : poller.stop()))

  return { backups, restores, reload, poller }
}
