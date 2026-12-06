// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Pure helpers for AutobotConfigSettings.vue (#19802): how a field of the whole-config blob
 * (`GET /api/settings/`) is edited.
 */

export type FieldKind = 'boolean' | 'number' | 'string' | 'json'

export function fieldKind(value: unknown): FieldKind {
  if (typeof value === 'boolean') return 'boolean'
  if (typeof value === 'number') return 'number'
  if (typeof value === 'string') return 'string'
  return 'json'
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** Section names the blob holds, in the order the backend sent them; non-object values are not sections. */
export function sectionNames(config: Record<string, unknown>): string[] {
  return Object.keys(config).filter((name) => isRecord(config[name]))
}

/** A detached copy, so editing a draft never touches the loaded config. */
export function cloneSection(value: Record<string, unknown>): Record<string, unknown> {
  return JSON.parse(JSON.stringify(value)) as Record<string, unknown>
}

function sameValue(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b)
}

/**
 * The leaf fields of `draft` that differ from `base`, keeping the nesting of objects so the backend's deep
 * merge applies them; lists and scalars are compared whole. `{}` when nothing changed.
 */
export function changedFields(base: Record<string, unknown>, draft: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(draft)) {
    const before = base[key]
    if (isRecord(value) && isRecord(before)) {
      const nested = changedFields(before, value)
      if (Object.keys(nested).length > 0) out[key] = nested
    } else if (!sameValue(before, value)) {
      out[key] = value
    }
  }
  return out
}

export function formatJson(value: unknown): string {
  return JSON.stringify(value, null, 2) ?? 'null'
}

/** Parse a JSON field's text; `ok: false` when it is not valid JSON. */
export function parseJson(text: string): { ok: true; value: unknown } | { ok: false } {
  try {
    return { ok: true, value: JSON.parse(text) as unknown }
  } catch {
    return { ok: false }
  }
}

/** A number field's text as a number; `null` when blank or not a finite number. */
export function parseNumber(text: string): number | null {
  if (text.trim() === '') return null
  const value = Number(text)
  return Number.isFinite(value) ? value : null
}
