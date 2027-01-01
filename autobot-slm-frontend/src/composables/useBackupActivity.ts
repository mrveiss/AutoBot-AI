// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The backups and restores the Backups page shows, read again for as long as one of them has not ended
 * (#24267, #24387). One poller serves both; it stops with the component.
 */
import { computed, ref, shallowRef, watch } from 'vue'
import { createLogger, httpErrorText, useLatestRequest } from '@autobot/ui'
import { useBackupRecordsApi, type RestoreRecord } from '@/composables/useBackupRecordsApi'
import { throwUnlessLoaded, useDashboardPoller } from '@/composables/useDashboardPoller'
import { useSlmApi } from '@/composables/useSlmApi'
import { BACKUP_POLL_MS } from '@/constants/api-timeouts'
import i18n from '@/i18n'
import type { Backup } from '@/types/slm'

const logger = createLogger('BackupActivity')

/**
 * One list, its load status and a `load` that says whether the read worked.
 *
 * Unlike `useLatestLoad`, a new read leaves the last error in place until a read works: this page reads
 * every few seconds, and an alert that is taken away and put back would be announced again each time.
 */
function useList<T>(read: () => Promise<T[]>, what: string) {
  const requests = useLatestRequest()
  const rows = shallowRef<T[]>([])
  const wasRead = ref(false)
  const error = ref<string | null>(null)
  const pending = ref(0)

  /** True when the read worked, or when a newer one has taken its place. */
  async function load(): Promise<boolean> {
    const token = requests.begin()
    pending.value += 1
    try {
      const found = await read()
      if (!requests.isCurrent(token)) return true
      rows.value = found
      wasRead.value = true
      error.value = null
      return true
    } catch (err) {
      if (!requests.isCurrent(token)) return true
      logger.warn(`The ${what} could not be read:`, err)
      error.value = httpErrorText(err, i18n.global.t('common.errors.unknown'))
      return false
    } finally {
      pending.value -= 1
    }
  }

  /** The first read only: later ones keep showing what is there. */
  const loading = computed(() => pending.value > 0 && !wasRead.value)
  const busy = computed(() => pending.value > 0)

  return { rows, loading, busy, error, wasRead, load }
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
  /**
   * One tick. While a read is under way none is added: a newer one would take its place, and with answers
   * slower than the pause none would ever be shown. The skipped tick never settles, so that it counts
   * neither as a failure nor as a success towards the poller's pause.
   */
  async function tick(): Promise<void> {
    if (backups.busy.value || restores.busy.value) return new Promise<void>(() => {})
    throwUnlessLoaded(await reload())
  }
  const poller = useDashboardPoller(tick, BACKUP_POLL_MS)
  watch(unfinished, (follow) => (follow ? poller.start('') : poller.stop()))

  return { backups, restores, reload, poller }
}
