// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The host id remembered under `key`, or null.
 *
 * Only the id is remembered (#24472): an entry holding more than that is cut
 * down to its id, and one with no id to take is not used.
 */
export function rememberedHostId(storage: Storage, key: string): string | null {
  const saved = storage.getItem(key)
  if (!saved?.startsWith('{')) return saved || null

  let id: unknown
  try {
    id = (JSON.parse(saved) as { id?: unknown }).id
  } catch {
    return null
  }
  if (typeof id !== 'string' || !id) return null

  storage.setItem(key, id)
  return id
}
