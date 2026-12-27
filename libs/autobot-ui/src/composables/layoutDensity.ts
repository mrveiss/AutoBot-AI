// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Layout density names, storage and document application shared by both frontends (#22008).
 *
 * The user frontend's usePreferences and the SLM's useSlmDensity both use this module, so
 * they agree on the three densities, on `data-layout-density`, and on where the choice is
 * stored. What a density means is CSS: ../tokens/density.css.
 */

/** Smallest to largest, the order in which a control offers them. */
export const LAYOUT_DENSITIES = ['compact', 'comfortable', 'spacious'] as const
export type LayoutDensity = (typeof LAYOUT_DENSITIES)[number]

export const DEFAULT_LAYOUT_DENSITY: LayoutDensity = 'comfortable'

/** localStorage key of the preferences object; the density is its `layoutDensity` field. */
export const PREFERENCES_STORAGE_KEY = 'autobot-preferences'

/** `value` when it is a density, else the default: a stored value may be old or edited by hand. */
export function normaliseLayoutDensity(value: unknown): LayoutDensity {
  return (LAYOUT_DENSITIES as readonly unknown[]).includes(value) ? (value as LayoutDensity) : DEFAULT_LAYOUT_DENSITY
}

/** Puts the page into a density; ../tokens/density.css does the rest. */
export function applyLayoutDensity(density: LayoutDensity): void {
  document.documentElement.setAttribute('data-layout-density', density)
}

/** The stored preferences object, or an empty one when nothing readable is stored. */
function storedPreferences(): Record<string, unknown> {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(PREFERENCES_STORAGE_KEY) ?? '{}')
    return parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : {}
  } catch {
    return {}
  }
}

/** The stored density, or the default. */
export function readStoredLayoutDensity(): LayoutDensity {
  return normaliseLayoutDensity(storedPreferences().layoutDensity)
}

/**
 * Stores the density and leaves the other stored preferences as they are. Returns false when
 * storage is unavailable, in which case the choice lasts for this visit only.
 */
export function writeStoredLayoutDensity(density: LayoutDensity): boolean {
  try {
    localStorage.setItem(PREFERENCES_STORAGE_KEY, JSON.stringify({ ...storedPreferences(), layoutDensity: density }))
    return true
  } catch {
    return false
  }
}
