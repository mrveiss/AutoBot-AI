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

/** A field the view shows but never saves, with why (the note shown to the admin is `noteKey`). */
export interface ReadOnlyField {
  reason: string
  noteKey: string
  /** The dedicated SLM view that edits this setting, when one exists. */
  linkTo?: { name: string }
}

/**
 * Fields of the whole-config blob that are rendered read-only, keyed `section.field`. Save never sends them:
 * an edit either lands on a path the reader never uses or is dropped by the backend while "saved" is shown.
 */
export const READ_ONLY_FIELDS: Readonly<Record<string, ReadOnlyField>> = {
  'backend.llm': {
    reason:
      'get_llm_config() returns the stored backend.llm wrapped in `unified`, so an edit would write ' +
      'backend.llm.unified.*, a path the model reader never uses; no write contract maps the projection back',
    noteKey: 'autobotConfigSettings.readOnly.llm',
    linkTo: { name: 'settings-admin-llm' },
  },
  'backend.server_host': {
    reason:
      'the reported dial host, not the bind setting: on save the backend restores the value stored in ' +
      'config.yaml (config_service._keep_persisted_bind_host), so an edit would be discarded',
    noteKey: 'autobotConfigSettings.readOnly.serverHost',
  },
  'logging.log_levels': {
    reason: 'generated at runtime and dropped on save (config_save_normalize.normalize_logging_for_save)',
    noteKey: 'autobotConfigSettings.readOnly.logLevels',
  },
}

export function readOnlyFor(section: string, field: string): ReadOnlyField | undefined {
  return READ_ONLY_FIELDS[`${section}.${field}`]
}

function withoutReadOnly(section: string, value: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(value).filter(([field]) => !readOnlyFor(section, field)))
}

/** `changedFields` for one section, never including a read-only field. */
export function changedEditableFields(
  section: string,
  base: Record<string, unknown>,
  draft: Record<string, unknown>,
): Record<string, unknown> {
  return changedFields(withoutReadOnly(section, base), withoutReadOnly(section, draft))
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
