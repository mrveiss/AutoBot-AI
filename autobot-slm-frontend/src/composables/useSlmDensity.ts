// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * useSlmDensity.ts - SLM layout density (#22008).
 *
 * The densities, the storage and the `data-layout-density` attribute are the shared kit's
 * layoutDensity module, which the user frontend uses too; the sizes are the kit's density.css.
 */

import { ref } from 'vue'
import {
  DEFAULT_LAYOUT_DENSITY, LAYOUT_DENSITIES, applyLayoutDensity, createLogger,
  readStoredLayoutDensity, writeStoredLayoutDensity, type LayoutDensity,
} from '@autobot/ui'

const logger = createLogger('Density')

/** i18n keys for the density names, same wording as the user app's preferences. */
export const DENSITY_LABEL_KEYS: Record<LayoutDensity, string> = {
  compact: 'settings.generalSettings.densityCompact',
  comfortable: 'settings.generalSettings.densityComfortable',
  spacious: 'settings.generalSettings.densitySpacious',
}

/** Shared reactive state across all consumers. */
const currentDensity = ref<LayoutDensity>(DEFAULT_LAYOUT_DENSITY)

/** SLM layout density, kept in this browser. */
export function useSlmDensity() {
  function set(density: LayoutDensity): void {
    currentDensity.value = density
    applyLayoutDensity(density)
    if (!writeStoredLayoutDensity(density)) logger.warn('Layout density not stored: browser storage is unavailable')
  }

  function init(): void {
    currentDensity.value = readStoredLayoutDensity()
    applyLayoutDensity(currentDensity.value)
  }

  return { density: currentDensity, availableDensities: LAYOUT_DENSITIES, set, init }
}
