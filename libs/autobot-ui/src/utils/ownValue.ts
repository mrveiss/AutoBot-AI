// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * A lookup in a plain table by a key from outside the app (#24005).
 *
 * `table[key] ?? fallback` skips the fallback for a key such as `constructor`: every object inherits a function
 * by that name, and the page then shows it as a class, an icon name or a word.
 */

/** What `table` itself holds under `key`, or `fallback` when it holds nothing there. */
export function ownValue<T extends object>(
  table: T | null | undefined,
  key: PropertyKey | null | undefined,
  fallback: NonNullable<T[keyof T]>,
): NonNullable<T[keyof T]>
export function ownValue<T extends object, F>(
  table: T | null | undefined,
  key: PropertyKey | null | undefined,
  fallback: F,
): NonNullable<T[keyof T]> | F
export function ownValue(table: object | null | undefined, key: PropertyKey | null | undefined, fallback: unknown): unknown {
  if (table == null || key == null) return fallback
  // Read first: a reactive table then re-runs its reader when the key is added; the own-key check alone does not.
  const value = (table as Record<PropertyKey, unknown>)[key]
  return value != null && Object.prototype.hasOwnProperty.call(table, key) ? value : fallback
}
