// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { ref, watch } from 'vue'
import { createLogger } from '@/utils/debugUtils'
import { ownValue } from '@autobot/ui'

// Create scoped logger for useDisplaySettings
const logger = createLogger('useDisplaySettings')

const DISPLAY_SETTINGS_KEY = 'autobot_display_settings'

export interface DisplaySettings {
  showThoughts: boolean
  showJson: boolean
  showUtility: boolean
  showPlanning: boolean
  showDebug: boolean
  showSources: boolean
  autoScroll: boolean
  // #11997: opt-in end-user provider-fallback chip (default OFF, preserving the
  // 'invisible by default' design intent of umbrella #11994).
  showFallbackChip: boolean
}

const getDefaultSettings = (): DisplaySettings => ({
  showThoughts: true,
  showJson: true,
  showUtility: true,  // Changed: Show utility messages by default to prevent disappearing messages
  showPlanning: true, // Issue #352: Enable by default for multi-step task visibility
  showDebug: false,   // Keep debug hidden by default (verbose)
  showSources: true,  // Changed: Show sources by default for transparency
  autoScroll: true,
  showFallbackChip: false // #11997: opt-in, off by default (invisible unless enabled)
})

const loadDisplaySettings = (): DisplaySettings => {
  try {
    const saved = localStorage.getItem(DISPLAY_SETTINGS_KEY)
    if (saved) {
      return { ...getDefaultSettings(), ...JSON.parse(saved) }
    }
  } catch (error) {
    logger.warn('[DisplaySettings] Failed to load settings:', error)
  }
  return getDefaultSettings()
}

const saveDisplaySettings = (settings: DisplaySettings) => {
  try {
    localStorage.setItem(DISPLAY_SETTINGS_KEY, JSON.stringify(settings))
  } catch (error) {
    logger.warn('[DisplaySettings] Failed to save settings:', error)
  }
}

// Shared reactive state
const displaySettings = ref<DisplaySettings>(loadDisplaySettings())

// Watch for changes and save to localStorage
watch(displaySettings, (newSettings) => {
  saveDisplaySettings(newSettings)
}, { deep: true })

export function useDisplaySettings() {
  const getSetting = (key: keyof DisplaySettings): boolean => {
    return ownValue(displaySettings.value, key, false)
  }

  const setSetting = (key: keyof DisplaySettings, value: boolean) => {
    displaySettings.value[key] = value
  }

  const toggleSetting = (key: keyof DisplaySettings) => {
    displaySettings.value[key] = !displaySettings.value[key]
  }

  const resetSettings = () => {
    displaySettings.value = getDefaultSettings()
  }

  return {
    displaySettings,
    getSetting,
    setSetting,
    toggleSetting,
    resetSettings
  }
}
