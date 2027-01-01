// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24526: the delete request of both file routes, and the questions the server can answer it with.
import { isHttpError } from '@autobot/ui'

/** Each flag is set only after a person said yes to the matching question. */
export interface DeleteFlags {
  recursive?: boolean
  force?: boolean
}

// 409 codes of `DELETE /files/delete` and `/sandbox/files/delete`, each with the flag that answers it.
const REFUSAL_FLAGS = {
  folder_not_empty: 'recursive',
  uncommitted_work: 'force',
  uncommitted_work_unknown: 'force',
} as const

export interface DeleteRefusal {
  code: keyof typeof REFUSAL_FLAGS
  flag: keyof DeleteFlags
  count: number
}

/** The question the server asks back, or null when the failure is a plain failure. */
export function deleteRefusal(error: unknown): DeleteRefusal | null {
  if (!isHttpError(error) || error.status !== 409) return null
  const code = error.code as DeleteRefusal['code'] | null
  if (!code || !Object.hasOwn(REFUSAL_FLAGS, code)) return null
  const { count } = error.details?.detail as { count?: number | null }
  return { code, flag: REFUSAL_FLAGS[code], count: count ?? 0 }
}

/** The query of both delete routes; a flag is sent only when it is true. */
export function deleteQuery(path: string, { recursive, force }: DeleteFlags = {}): { path: string } & DeleteFlags {
  return { path, ...(recursive ? { recursive } : {}), ...(force ? { force } : {}) }
}
