// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What the SLM keeps beside the list of backups: how each restore ended (#24387), and what a backup of
 * the secrets store needs so that it is not refused later (#24267).
 *
 * The types mirror `services/restore_record.py` and `api/secrets_backup_status.py` of the SLM backend.
 */
import { makeAxiosCompatClient } from '@/utils/slmApiCompat'

const client = makeAxiosCompatClient()

export interface RestoreRecord {
  job_id: string
  backup_id: string
  node_id: string
  state: 'running' | 'succeeded' | 'failed' | 'interrupted'
  /** What the restore said; it can name paths on the node. */
  message: string
  /** Set when the message is one of the server's fixed sentences, which the page can then word itself. */
  code?: string | null
  started_at: string
  ended_at: string | null
}

export interface SecretsBackupRules {
  /** A node with none of these roles has no secrets store to back up. */
  node_roles: string[]
  clock_skew_tolerance_s: number
  /** The server's clock when it answered: it stamped the backups, and the browser's may be off. */
  server_time: string
}

export function useBackupRecordsApi() {
  async function getRestores(): Promise<RestoreRecord[]> {
    return (await client.get<{ restores: RestoreRecord[] }>('/stateful/restores')).data.restores
  }

  async function getSecretsBackupRules(): Promise<SecretsBackupRules> {
    return (await client.get<SecretsBackupRules>('/stateful/secrets-backup-rules')).data
  }

  return { getRestores, getSecretsBackupRules }
}
