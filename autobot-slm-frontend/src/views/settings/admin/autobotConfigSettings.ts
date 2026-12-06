// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Pure helpers for AutobotConfigSettings.vue (#19802): how a field of the whole-config blob
 * (`GET /api/settings/`) is edited, and which fields are recorded as edited somewhere else.
 */

export type FieldKind = 'boolean' | 'number' | 'string' | 'json'

/** Where a section's field is edited instead of here. `path` is an SLM route; no path means the main app. */
export interface ElsewhereRecord {
  /** Field names, hidden here and sent back unchanged. */
  fields: string[]
  /** SLM route that edits them; absent when the field is a per-person setting in the main app. */
  path?: string
}

/**
 * Per section, the fields another surface owns (#19802, owner rulings 2026-12-05). A field listed here is not
 * shown, but it stays in the section object that is saved, so a save never drops it.
 */
export const EDITED_ELSEWHERE: Readonly<Record<string, ElsewhereRecord[]>> = {
  ui: [{ fields: ['theme'], path: '/settings' }],
  backend: [{ fields: ['llm'], path: '/settings/admin/llm' }],
  voice_interface: [{ fields: ['voice', 'speech_rate'] }],
}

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

export function hiddenFields(section: string): string[] {
  return (EDITED_ELSEWHERE[section] ?? []).flatMap((record) => record.fields)
}

/** The fields of a section this view edits: every key not recorded as edited elsewhere. */
export function editableFields(section: string, value: Record<string, unknown>): string[] {
  const hidden = new Set(hiddenFields(section))
  return Object.keys(value).filter((name) => !hidden.has(name))
}

/** A detached copy, so editing a draft never touches the loaded config. */
export function cloneSection(value: Record<string, unknown>): Record<string, unknown> {
  return JSON.parse(JSON.stringify(value)) as Record<string, unknown>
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
